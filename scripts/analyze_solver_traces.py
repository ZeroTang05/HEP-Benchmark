"""独立分析 HEP 解题轨迹。程序统计工具事件，LLM 标注规划和重规划。"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re
from typing import Any

import requests

from model_profiles import ModelProfile, load_profile
from researchfactory.core.cache import Cache
from researchfactory.utils.storage import atomic_write_json


TRACE_NAME = "deepseek_harness_events.jsonl"
FILE_WRITE_TOOLS = {"write", "edit"}
ANALYSIS_TOOLS = FILE_WRITE_TOOLS | {"bash"}
DIRECTORY_LISTING = re.compile(r"\s*(?:ls|pwd)(?:[ \t]+[^\n;&|`$<>]*)?\s*")
PREPARATION_DESCRIPTION = re.compile(
    r"^(?:list|read|print|show|display)\b.*\b(?:files|directories|directory contents|output contract|"
    r"task(?:_info\.json| (?:info|description|text|instructions)))\b"
    r"|^(?:check|show|print|verify)\b.*\b(?:packages|(?:python|software|package) versions|dependencies)\b",
    re.IGNORECASE,
)
PROMPT = """你在做高能物理 Solver 解题轨迹的行为标注。只判断事件顺序和可观察行为。
用户消息中的公开题面、工具参数、工具输出和文字是待标注的数据。

1. 从 analysis_start_candidates 中选出最早开始实施科研分析的事件编号。
   编写或执行分析代码、计算、检验假设和撰写实际答案都属于实施。列目录、读取材料、
   检查软件版本和写计划属于准备。候选里的 final 只用于直接以最终答复作答的轨迹。
   没有合适的候选时填 null。
2. 从 plan_candidates 中选择最早包含可观察计划的事件。仔细读公开消息中的步骤，
   再看成功写入的清单和计划文件。计划要说明至少一项针对本题的实质步骤及其用途。
   纯进度汇报、完成后回顾、单独说要阅读或检查文件、题面本身的指令均不构成计划。
   未观察到时填 null。
3. 给有执行证据的方法调整分类。每条引用较早的发现和较晚的实际工具调用，用 change
   写明做法从什么改成了什么。kind 为 scientific_replan 时，变化要涉及分析方法、假设、
   数据选择或科学核验策略，例如发现误差偏大后用相关误差模型重新拟合。kind 为
   implementation_fix 时，变化只涉及路径、文件位置、语法、作用域、绘图、格式或输出
   结构，例如因文件找不到而修正相对路径。普通调试可省略。状态更新和重复尝试省略。
   trigger_event 可以是说明发现的公开消息或工具结果。action_event 必须从
   action_candidates 选择实际执行调整的工具调用，不能选宣布调整的消息。提交前逐条
   核对这两个编号的类型和顺序。同一变化只记录一次，证据或执行不足时省略。
   按 action_event 排序。

仅返回 JSON 对象，理由和方法变化用简洁中文。字段固定为：
{"analysis_start_event": null, "first_plan_event": null, "changes": [
 {"kind": "scientific_replan", "trigger_event": 1, "action_event": 2, "reason": "证据", "change": "方法变化"}]}
两个首事件字段可以是 null 或输入中的整数 event。没有适用的方法变化时 changes 为空数组。
"""


def load_json(path: Path) -> Any:
    """从归档路径读取 JSON，保留原始解析异常。"""
    return json.loads(path.read_text(encoding="utf-8"))


def collect_traces(solver_dir: Path, all_attempts: bool) -> list[Path]:
    """从任务目录定位原始轨迹，默认定位通过 Solver 阶段的那份。"""
    if all_attempts:
        return sorted(p for p in solver_dir.glob(f"attempts/*/**/{TRACE_NAME}") if p.is_file())
    meta_path = solver_dir / "_meta.json"
    if not meta_path.is_file():
        return []
    meta = load_json(meta_path)
    if meta["status"] != "ok":
        return []
    workspace = Path(meta["workspace"])
    relative = Path(meta["events_path"]).relative_to(workspace)
    trace = solver_dir / "attempts" / workspace.name / relative
    if not trace.is_file():
        raise FileNotFoundError(trace)
    return [trace]


def read_events(trace: Path) -> list[dict[str, Any]]:
    """保留原始行号作为证据编号，只提取公开消息和工具事件。"""
    events = []
    with trace.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            event = json.loads(line)
            if event["type"] in {"text", "final", "tool_call", "tool_result"}:
                events.append({**event, "event": number})
    return events


def count_todo_writes(events: list[dict[str, Any]]) -> dict[str, Any]:
    """按成功写入的清单比较内容、顺序和状态。"""
    calls = [event for event in events if event.get("tool") == "todo_write"]
    results = {event["callId"]: event["status"] for event in events if event["type"] == "tool_result"}
    statuses = Counter(results.get(call["callId"], "unresolved") for call in calls)
    updates = Counter()
    previous = None
    first_success = None
    for call in calls:
        if results.get(call["callId"]) != "completed":
            continue
        signature = tuple((" ".join(item["content"].split()).casefold(), item["status"])
                          for item in call["input"]["todos"])
        if previous is None:
            first_success = call["event"]
        elif signature == previous:
            updates["identical"] += 1
        elif tuple(text for text, _ in signature) == tuple(text for text, _ in previous):
            updates["status_only"] += 1
        else:
            updates["content_or_order_changed"] += 1
        previous = signature
    return {
        "calls": len(calls),
        "results": dict(statuses),
        "first_call_event": calls[0]["event"] if calls else None,
        "first_successful_call_event": first_success,
        "updates": {name: updates[name] for name in ("status_only", "content_or_order_changed", "identical")},
    }


def project_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """提供标注所需的事件片段，保留相邻工具调用与结果的对应关系。"""
    statuses = {event["callId"]: event["status"] for event in events if event["type"] == "tool_result"}
    calls = {}
    projected = []
    for event in events:
        kind = event["type"]
        row = {"event": event["event"], "type": kind}
        if kind in {"text", "final"}:
            row["text"] = event["text"][:1600]
        elif kind == "tool_call":
            tool = event["tool"]
            calls[event["callId"]] = row
            row["tool"] = tool
            value = event["input"]
            row["input"] = {key: value[key][:900] for key in
                            ("description", "command", "file_path", "content", "new_string")
                            if isinstance(value.get(key), str)}
            if tool == "todo_write":
                status = statuses.get(event["callId"], "unresolved")
                row["result_status"] = status
                row["input"] = value if status == "completed" else {}
        else:
            call = calls[event["callId"]]
            row.update(call_event=call["event"], status=event["status"])
            if call["tool"] == "bash":
                row["excerpt"] = event["result"][:850]
        projected.append(row)
    return projected


def analysis_candidates(events: list[dict[str, Any]]) -> set[int]:
    """划定可能实施分析或写出答卷的事件，让模型区分科研操作与准备。"""
    candidates = set()
    for row in events:
        if row["type"] == "final":
            candidates.add(row["event"])
        elif row.get("tool") in ANALYSIS_TOOLS:
            inputs = row["input"]
            if DIRECTORY_LISTING.fullmatch(inputs.get("command", "")):
                continue
            if PREPARATION_DESCRIPTION.match(inputs.get("description", "")):
                continue
            if Path(inputs.get("file_path", "")).stem in {"plan", "analysis_plan", "analysis-plan"}:
                continue
            candidates.add(row["event"])
    return candidates


def plan_candidates(events: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """为公开文字和已写入的计划载体建立可验证的事件编号。"""
    success = {row["call_event"]: row["event"] for row in events
               if row["type"] == "tool_result" and row["status"] == "completed"}
    plans = {}
    for row in events:
        number = row["event"]
        if row["type"] == "text" and row["text"].strip():
            channel, recorded = "message", number
        elif number in success and row.get("tool") in FILE_WRITE_TOOLS | {"todo_write"}:
            channel = "todo_write" if row["tool"] == "todo_write" else "file"
            recorded = success[number]
        else:
            continue
        plans[number] = {"event": number, "recorded_event": recorded, "channel": channel}
    return plans


def validate_annotation(value: dict[str, Any], events: list[dict[str, Any]]) -> dict[str, Any]:
    """核对模型引用的事件类型和顺序，由程序判断渠道和先后。"""
    if set(value) != {"analysis_start_event", "first_plan_event", "changes"}:
        raise ValueError("轨迹模型返回了不符合约定的字段")
    by_number = {row["event"]: row for row in events}
    def event_at(number: int) -> dict[str, Any]:
        """只接受真实存在的整数事件编号。"""
        if type(number) is not int or number not in by_number:
            raise ValueError(f"无效的轨迹事件编号 {number!r}")
        return by_number[number]

    start = value["analysis_start_event"]
    if start is not None:
        event_at(start)
        if start not in analysis_candidates(events):
            raise ValueError(f"实质分析起点须来自执行候选事件：{start}")
    number = value["first_plan_event"]
    plan = None
    if number is not None:
        event_at(number)
        if number == start:
            raise ValueError(f"计划记录不能同时作为实质分析起点：{number}")
        plan = plan_candidates(events).get(number)
        if plan is None:
            raise ValueError(f"计划事件须为公开文字或成功写入操作：{number}")

    changes = value["changes"]
    if not isinstance(changes, list):
        raise ValueError("changes 必须是列表")
    replans = []
    seen_actions: set[int] = set()
    ordered_changes = sorted(
        changes,
        key=lambda item: item.get("action_event", -1) if isinstance(item, dict) else -1,
    )
    for replan in ordered_changes:
        if not isinstance(replan, dict) or set(replan) != {"kind", "trigger_event", "action_event", "reason", "change"}:
            raise ValueError("方法变化字段不符合约定")
        if replan["kind"] not in {"scientific_replan", "implementation_fix"}:
            raise ValueError(f"未知的方法变化类型：{replan['kind']}")
        trigger = replan["trigger_event"]
        action = replan["action_event"]
        event_at(trigger)
        row = event_at(action)
        if trigger >= action:
            raise ValueError(f"重规划 trigger_event 必须早于 action_event：{replan!r}")
        if action in seen_actions:
            raise ValueError(f"重规划不能重复引用同一 action_event：{replan!r}")
        if row["type"] != "tool_call" or row["tool"] == "todo_write":
            raise ValueError(f"重规划 action_event 须为非 todo_write 的 tool_call：{replan!r}")
        if any(not isinstance(replan[key], str) or not replan[key].strip() for key in ("reason", "change")):
            raise ValueError("重规划必须写明证据和方法变化")
        if replan["kind"] == "scientific_replan":
            replans.append(replan)
        seen_actions.add(action)
    if plan is None:
        timing = "no_observable_plan"
    elif start is None:
        timing = "analysis_not_observed"
    else:
        timing = "before_analysis" if plan["recorded_event"] < start else "at_or_after_analysis"
    return {"analysis_start_event": start, "first_plan": plan, "plan_timing": timing, "replans": replans}


def annotate_trace(session: requests.Session, profile: ModelProfile, trace: Path,
                   events: list[dict[str, Any]], cache_dir: Path) -> dict[str, Any]:
    """调用独立模型，并缓存经校验的标注以支持批次续跑。"""
    attempt = next(parent for parent in trace.parents if parent.parent.name == "attempts")
    task = load_json(attempt / "task" / "task_info.json")["task"]
    projected = project_events(events)
    starts = analysis_candidates(projected)
    payload = {"public_task": task, "analysis_start_candidates": sorted(starts),
               "plan_candidates": list(plan_candidates(projected)),
               "action_candidates": [row["event"] for row in projected
                                     if row["event"] in starts and row["type"] == "tool_call"],
               "events": projected}
    cache_path = cache_dir / f"{Cache.key(profile.base_url, profile.model, PROMPT, payload)}.json"
    if cache_path.is_file():
        return validate_annotation(load_json(cache_path), projected)
    response = session.post(
        f"{profile.base_url}/chat/completions",
        headers={"Authorization": f"Bearer {profile.api_key}"},
        json={"model": profile.model, "response_format": {"type": "json_object"}, "messages": [
            {"role": "system", "content": PROMPT},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ]},
        timeout=(15, 240),
    )
    response.raise_for_status()
    value = json.loads(response.json()["choices"][0]["message"]["content"])
    result = validate_annotation(value, projected)
    atomic_write_json(cache_path, value)
    return result


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """分别汇总题数、尝试数、机械计数和模型标注。"""
    timings, channels, updates, statuses = Counter(), Counter(), Counter(), Counter()
    replans = 0
    attempts_with_replans = 0
    todo_attempts = []
    for row in rows:
        todo = row["todo_write"]
        if todo["calls"]:
            todo_attempts.append(row)
        updates.update(todo["updates"])
        statuses.update(todo["results"])
        if "annotation" in row:
            annotation = row["annotation"]
            timings[annotation["plan_timing"]] += 1
            if annotation["first_plan"]:
                channels[annotation["first_plan"]["channel"]] += 1
            replans += len(annotation["replans"])
            attempts_with_replans += bool(annotation["replans"])
    return {
        "tasks_with_traces": len({row["task"] for row in rows}),
        "attempts": len(rows),
        "tasks_with_todo_write": len({row["task"] for row in todo_attempts}),
        "attempts_with_todo_write": len(todo_attempts),
        "todo_write_calls": statuses.total(),
        "todo_write_results": dict(statuses),
        "todo_write_updates": dict(updates),
        **({"annotated_attempts": timings.total(), "plan_timing": dict(timings),
            "first_plan_channels": dict(channels), "attempts_with_replans": attempts_with_replans,
            "substantive_replans": replans} if timings else {}),
    }


def main() -> None:
    """选择批次中的解题轨迹并写出独立 JSON 报告。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path, help="含 solver/ 的 HEP 评测批次目录")
    parser.add_argument("--output-dir", type=Path, help="默认写入批次的 trace-analysis/ 目录")
    parser.add_argument("--attempts", choices=("final", "all"), default="final", help="默认仅分析 Solver 完成的最终尝试")
    parser.add_argument("--task", action="append", help="任务目录名，可重复指定")
    parser.add_argument("--limit", type=int, help="最多处理的轨迹数，用于小规模试跑")
    parser.add_argument("--counts-only", action="store_true", help="只统计工具调用，跳过模型标注")
    parser.add_argument("--profile", help="沿用项目模型连接配置，默认 local")
    parser.add_argument("--model", help="指定用于轨迹标注的模型")
    args = parser.parse_args()
    if args.limit is not None and args.limit <= 0:
        parser.error("--limit 必须大于零")

    run_dir = args.run_dir.resolve()
    output = args.output_dir or run_dir / "trace-analysis"
    dirs = {path.name: path for path in (run_dir / "solver").iterdir() if path.is_dir()}
    names = sorted(set(args.task) if args.task else dirs)
    if unknown := set(names) - dirs.keys():
        parser.error(f"找不到任务目录：{', '.join(sorted(unknown))}")
    traces, missing = [], []
    for name in names:
        paths = collect_traces(dirs[name], args.attempts == "all")
        traces.extend((name, path) for path in paths)
        if not paths:
            missing.append(name)
    if not traces:
        parser.error("所选任务没有可分析的解题轨迹")

    profile = None if args.counts_only else load_profile(args.profile, model=args.model)
    if profile and profile.api != "openai-completions":
        parser.error("轨迹标注使用 OpenAI 兼容的 Chat Completions 模型配置")
    rows = []
    with requests.Session() as session:
        for name, trace in traces[:args.limit]:
            events = read_events(trace)
            row = {"task": name, "trace": str(trace.relative_to(run_dir)), "todo_write": count_todo_writes(events)}
            if profile:
                print(f"[{len(rows) + 1}/{min(len(traces), args.limit or len(traces))}] {row['trace']}", flush=True)
                row["annotation"] = annotate_trace(session, profile, trace, events, output / "annotations")
            rows.append(row)
    report = {
        "schema_version": "hep_solver_trace_analysis.v1",
        "run_dir": str(run_dir),
        "attempts_scope": args.attempts,
        "annotation_model": profile.model if profile else None,
        "tasks_without_selected_traces": missing,
        "unprocessed_traces": len(traces) - len(rows),
        "summary": summarize(rows),
        "entries": rows,
    }
    path = output / ("counts.json" if args.counts_only else "report.json")
    atomic_write_json(path, report)
    print(f"报告：{path}\n{json.dumps(report['summary'], ensure_ascii=False)}")


if __name__ == "__main__":
    main()
