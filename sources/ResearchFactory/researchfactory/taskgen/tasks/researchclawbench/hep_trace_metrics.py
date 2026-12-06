"""统计 Solver 轨迹中的工具调用次数与成功率，作为工具使用能力的客观辅助指标。"""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import re
from typing import Any


TOOL_CALL_METRICS_SCHEMA = "researchfactory.hep_tool_call_metrics.v1"
_NON_ZERO_EXIT = re.compile(r"\[exit code:\s*(-?\d+)\]\s*$")


def _bash_exit_code(result: Any) -> int | None:
    """从 bash 工具完整输出末尾提取退出码。"""
    if not isinstance(result, str):
        return None
    match = _NON_ZERO_EXIT.search(result)
    if match is None:
        return None
    return int(match.group(1))


def compute_tool_call_metrics(events_path: Path) -> dict[str, Any]:
    """解析完整 DeepSeek Harness 事件流，统计总调用数、分工具分布和成功率。

    说明：
    - 必须读取未截断的原始事件 JSONL，避免截断丢掉 bash 尾部的 `[exit code: N]`。
    - `tool_result.status != "completed"` 计为 harness_error 失败；
    - `bash` 工具即使 `status == "completed"`，若输出尾部退出码非 0，仍计为 non_zero_exit 失败；
    - 缺少匹配 `tool_result` 的调用计为 unresolved，不计入成功。
    """
    if not events_path.is_file():
        raise FileNotFoundError(f"Solver events trace not found: {events_path}")

    calls: list[tuple[str, str]] = []
    results_by_id: dict[str, dict[str, Any]] = {}
    with events_path.open("r", encoding="utf-8") as stream:
        for line_no, raw in enumerate(stream, start=1):
            text = raw.strip()
            if not text:
                continue
            try:
                event = json.loads(text)
            except json.JSONDecodeError as exc:
                raise ValueError(f"invalid JSON in trace {events_path} line {line_no}: {exc}") from exc
            kind = event.get("type")
            if kind == "tool_call":
                call_id = str(event["callId"])
                tool = str(event["tool"])
                calls.append((call_id, tool))
            elif kind == "tool_result":
                call_id = str(event["callId"])
                results_by_id[call_id] = event

    per_tool_counts: dict[str, Counter[str]] = {}
    per_tool_failures: dict[str, Counter[str]] = {}
    totals: Counter[str] = Counter()
    total_failures: Counter[str] = Counter()

    for call_id, tool in calls:
        bucket = per_tool_counts.setdefault(tool, Counter())
        failures = per_tool_failures.setdefault(tool, Counter())
        bucket["calls"] += 1
        totals["calls"] += 1
        result_event = results_by_id.get(call_id)
        if result_event is None:
            bucket["unresolved"] += 1
            totals["unresolved"] += 1
            continue
        status = result_event.get("status")
        if status != "completed":
            bucket["failed"] += 1
            totals["failed"] += 1
            failures["harness_error"] += 1
            total_failures["harness_error"] += 1
            continue
        if tool == "bash":
            exit_code = _bash_exit_code(result_event.get("result"))
            if exit_code is not None and exit_code != 0:
                bucket["failed"] += 1
                totals["failed"] += 1
                failures["non_zero_exit"] += 1
                total_failures["non_zero_exit"] += 1
                continue
        bucket["succeeded"] += 1
        totals["succeeded"] += 1

    by_tool: dict[str, dict[str, Any]] = {}
    for tool in sorted(per_tool_counts):
        c = per_tool_counts[tool]
        f = per_tool_failures[tool]
        n = c["calls"]
        by_tool[tool] = {
            "calls": n,
            "succeeded": c["succeeded"],
            "failed": c["failed"],
            "unresolved": c["unresolved"],
            "success_rate": c["succeeded"] / n if n else None,
            "failure_breakdown": {
                "harness_error": f["harness_error"],
                "non_zero_exit": f["non_zero_exit"],
            },
        }

    total_calls = totals["calls"]
    return {
        "schema_version": TOOL_CALL_METRICS_SCHEMA,
        "trace_path": str(events_path),
        "total_calls": total_calls,
        "succeeded_calls": totals["succeeded"],
        "failed_calls": totals["failed"],
        "unresolved_calls": totals["unresolved"],
        "success_rate": totals["succeeded"] / total_calls if total_calls else None,
        "failure_breakdown": {
            "harness_error": total_failures["harness_error"],
            "non_zero_exit": total_failures["non_zero_exit"],
        },
        "by_tool": by_tool,
    }


def aggregate_tool_call_metrics(items: list[dict[str, Any]]) -> dict[str, Any]:
    """汇总多道题的工具调用统计指标。"""
    total_calls = 0
    succeeded_calls = 0
    failed_calls = 0
    unresolved_calls = 0
    harness_error = 0
    non_zero_exit = 0
    per_tool: dict[str, Counter[str]] = {}
    per_tool_fail: dict[str, Counter[str]] = {}
    task_rates: list[float] = []

    for item in items:
        if not item:
            continue
        total_calls += int(item.get("total_calls", 0))
        succeeded_calls += int(item.get("succeeded_calls", 0))
        failed_calls += int(item.get("failed_calls", 0))
        unresolved_calls += int(item.get("unresolved_calls", 0))
        fb = item.get("failure_breakdown") or {}
        harness_error += int(fb.get("harness_error", 0))
        non_zero_exit += int(fb.get("non_zero_exit", 0))
        if item.get("success_rate") is not None:
            task_rates.append(float(item["success_rate"]))
        for tool, stats in (item.get("by_tool") or {}).items():
            c = per_tool.setdefault(tool, Counter())
            f = per_tool_fail.setdefault(tool, Counter())
            c["calls"] += int(stats.get("calls", 0))
            c["succeeded"] += int(stats.get("succeeded", 0))
            c["failed"] += int(stats.get("failed", 0))
            c["unresolved"] += int(stats.get("unresolved", 0))
            sfb = stats.get("failure_breakdown") or {}
            f["harness_error"] += int(sfb.get("harness_error", 0))
            f["non_zero_exit"] += int(sfb.get("non_zero_exit", 0))

    by_tool = {}
    for tool in sorted(per_tool):
        c = per_tool[tool]
        f = per_tool_fail[tool]
        n = c["calls"]
        by_tool[tool] = {
            "calls": n,
            "succeeded": c["succeeded"],
            "failed": c["failed"],
            "unresolved": c["unresolved"],
            "success_rate": c["succeeded"] / n if n else None,
            "failure_breakdown": {
                "harness_error": f["harness_error"],
                "non_zero_exit": f["non_zero_exit"],
            },
        }

    return {
        "schema_version": TOOL_CALL_METRICS_SCHEMA,
        "tasks_counted": len(items),
        "total_calls": total_calls,
        "succeeded_calls": succeeded_calls,
        "failed_calls": failed_calls,
        "unresolved_calls": unresolved_calls,
        "micro_success_rate": succeeded_calls / total_calls if total_calls else None,
        "macro_success_rate": sum(task_rates) / len(task_rates) if task_rates else None,
        "failure_breakdown": {
            "harness_error": harness_error,
            "non_zero_exit": non_zero_exit,
        },
        "by_tool": by_tool,
    }
