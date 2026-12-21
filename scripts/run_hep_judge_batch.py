"""对已完成的 HEP Solver 答卷执行并行 LLM Judge 科学评审并汇总 8 维度能力雷达与一致审计。"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import shutil
import sys
import threading
import time
import traceback
import uuid
from typing import Any

from dotenv import dotenv_values

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
sys.path.insert(0, str(PROJECT_ROOT / "sources/ResearchFactory"))

from model_profiles import load_profile  # noqa: E402
from researchfactory.taskgen.tasks.researchclawbench.hep_evaluator import CONTRACT as EVALUATOR  # noqa: E402
from researchfactory.taskgen.tasks.researchclawbench.hep_judge import (  # noqa: E402
    observable_trace,
    run_hep_judge,
    uses_trace,
    validate_judgement,
)
from researchfactory.taskgen.tasks.researchclawbench.hep_rubric import CAPABILITIES  # noqa: E402
from researchfactory.taskgen.tasks.researchclawbench.hep_trace_metrics import (  # noqa: E402
    aggregate_tool_call_metrics,
)
from researchfactory.utils.storage import atomic_write_json  # noqa: E402


def _resolve_local_attempt(solver_task_dir: Path, meta: dict[str, Any]) -> tuple[Path, Path]:
    """兼容跨机同步的 Solver 产物，将 solution/ 与事件流路径解析到当前机器的实际目录。"""
    artifacts = Path(str(meta.get("artifacts") or ""))
    events = Path(str(meta.get("events_path") or ""))
    if artifacts.is_dir() and events.is_file():
        return artifacts, events
    # 跨机 rsync 后按 attempts/<attempt_id>/ 相对结构自动重定位。
    attempt_name = artifacts.parent.name if artifacts.name == "solution" else ""
    if attempt_name:
        local_attempt = solver_task_dir / "attempts" / attempt_name
        local_sol = local_attempt / "solution"
        local_ev = local_attempt / "agent_trace/deepseek_harness_events.jsonl"
        if local_sol.is_dir() and local_ev.is_file():
            return local_sol, local_ev
    attempts = sorted(
        (p for p in (solver_task_dir / "attempts").glob("*") if (p / "solution").is_dir()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not attempts:
        raise FileNotFoundError(f"未找到 Solver 答卷目录：{solver_task_dir}")
    latest = attempts[0]
    return latest / "solution", latest / "agent_trace/deepseek_harness_events.jsonl"


def discover_ready_solver_tasks(
    review_root: Path,
    solver_root: Path,
    *,
    task_names: list[str] | None = None,
    limit: int | None = None,
) -> list[tuple[str, Path, Path, Path, Path]]:
    """发现所有已完成 Solver（status=ok）且在 review_root 中存在的任务。"""
    selected = set(task_names) if task_names else None
    items: list[tuple[str, Path, Path, Path, Path]] = []
    for status_path in sorted((solver_root / "solver").glob("*/solver_status.json")):
        solver_task_dir = status_path.parent
        name = solver_task_dir.name
        if selected is not None and name not in selected:
            continue
        status_data = json.loads(status_path.read_text(encoding="utf-8"))
        if status_data.get("status") != "ok":
            continue
        meta_path = solver_task_dir / "_meta.json"
        if not meta_path.is_file():
            continue
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("status") != "ok":
            continue
        task_root = review_root / name / "task"
        if not (task_root / "task_info.json").is_file():
            raise FileNotFoundError(f"审校题包缺失：{task_root}")
        solution_dir, events_path = _resolve_local_attempt(solver_task_dir, meta)
        eval_path = solver_root / "scores" / name / "evaluation.json"
        items.append((name, task_root, solution_dir, events_path, eval_path))
        if limit is not None and len(items) >= limit:
            break
    if not items:
        raise ValueError(f"未在 {solver_root} 找到状态为 ok 的 Solver 答卷")
    return items


def judge_one(
    name: str,
    task_root: Path,
    solution_dir: Path,
    events_path: Path,
    eval_path: Path,
    output_root: Path,
    *,
    model: str,
    reasoning_effort: str,
    judge_timeout: int,
) -> dict[str, Any]:
    """对单道已完成 Solver 的答卷运行严格 Judge、一致性审计与工具调用统计。"""
    judge_dir = output_root / "judge" / name
    status_path = judge_dir / "judge_status.json"
    started = time.monotonic()
    try:
        # 始终基于最新 checklist.json 重新生成 evaluation.json，确保原子小项与 critical_gates 同步生效。
        evaluation = EVALUATOR.evaluate(task_root, solution_dir).to_dict()
        eval_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(eval_path, evaluation)

        solver_trace = (
            observable_trace(events_path)
            if (events_path.is_file() and uses_trace(evaluation.get("rubric", []), evaluation.get("critical_gates")))
            else None
        )
        workspace = judge_dir / "attempts" / uuid.uuid4().hex[:12]
        result = run_hep_judge(
            task_root=task_root,
            solver_root=solution_dir,
            evaluation_path=eval_path,
            workspace=workspace,
            model=model,
            reasoning_effort=reasoning_effort,
            timeout=judge_timeout,
            solver_trace=solver_trace,
            solver_events_path=events_path if events_path.is_file() else None,
        )
        if not result.ok:
            raise RuntimeError(f"Judge 运行失败：{result.status}: {result.message}")

        result_dir = judge_dir / "result"
        result_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(workspace / "judge_result.json", result_dir / "judge_result.json")
        judgement = validate_judgement(
            result_dir / "judge_result.json",
            evaluation,
            solver_trace=solver_trace,
            solver_events_path=events_path if events_path.is_file() else None,
        )
        atomic_write_json(judge_dir / "judge_result.json", judgement)

        task_info = json.loads((task_root / "task_info.json").read_text(encoding="utf-8"))
        hep_task = task_info.get("hep_task") or {}
        audit = judgement.get("consistency_audit") or {}
        needs_manual_review = bool(judgement.get("needs_manual_review", False))
        gate_failed = judgement.get("critical_gate_failed") or []
        fully_accepted = (
            evaluation.get("passed") is True
            and judgement.get("scientific_assessment") == "accepted"
            and not needs_manual_review
            and not gate_failed
            and not audit.get("needs_secondary_review", False)
        )
        outcome: dict[str, Any] = {
            "workspace": name,
            "status": "ok",
            "judge_model": model,
            "judge_effort": reasoning_effort,
            "difficulty": hep_task.get("difficulty"),
            "primary_task_type": hep_task.get("primary_task_type"),
            "duration_s": round(float(result.duration_s or (time.monotonic() - started)), 2),
            "deterministic_score": evaluation.get("score"),
            "deterministic_passed": evaluation.get("passed"),
            "rubric_score": judgement.get("rubric_score"),
            "scientific_assessment": judgement.get("scientific_assessment"),
            "needs_manual_review": needs_manual_review,
            "manual_review_reasons": judgement.get("manual_review_reasons") or [],
            "critical_gate_failed": gate_failed,
            "consistency_audit": audit,
            "fully_accepted": fully_accepted,
            "capability_scores": judgement.get("capability_scores") or {},
            "tool_call_metrics": judgement.get("tool_call_metrics"),
        }
    except Exception as exc:  # noqa: BLE001 - 单题评审异常隔离
        judge_dir.mkdir(parents=True, exist_ok=True)
        (judge_dir / "judge_error.log").write_text(traceback.format_exc(), encoding="utf-8")
        outcome = {
            "workspace": name,
            "status": "failed",
            "judge_model": model,
            "duration_s": round(time.monotonic() - started, 2),
            "error_type": type(exc).__name__,
            "error": str(exc)[:1000],
        }
    atomic_write_json(status_path, outcome)
    return outcome


def write_judge_report(
    output_root: Path,
    *,
    review_root: Path,
    solver_root: Path,
    model: str,
    effort: str,
    profile_name: str,
    total_tasks: int,
    outcomes: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """实时汇总 Judge 评分、8 维度能力均值、核心门控失败与一致性审计统计。"""
    entries = [outcomes[name] for name in sorted(outcomes)]
    status_counts = Counter(e.get("status", "unknown") for e in entries)
    ok_entries = [e for e in entries if e.get("status") == "ok"]
    assessment_counts = Counter(str(e.get("scientific_assessment") or "unknown") for e in ok_entries)
    fully_accepted = sum(1 for e in ok_entries if e.get("fully_accepted") is True)
    needs_manual_review_tasks = sum(1 for e in ok_entries if e.get("needs_manual_review"))
    critical_gate_failed_tasks = sum(1 for e in ok_entries if e.get("critical_gate_failed"))
    audit_flagged = sum(1 for e in ok_entries if (e.get("consistency_audit") or {}).get("needs_secondary_review"))
    rubric_scores = [float(e["rubric_score"]) for e in ok_entries if isinstance(e.get("rubric_score"), (int, float))]
    det_scores = [float(e["deterministic_score"]) for e in ok_entries if isinstance(e.get("deterministic_score"), (int, float))]

    cap_summary: dict[str, Any] = {}
    for cap in CAPABILITIES:
        vals = [
            float(e["capability_scores"][cap])
            for e in ok_entries
            if isinstance(e.get("capability_scores"), dict) and cap in e["capability_scores"]
        ]
        cap_summary[cap] = {
            "scored_tasks": len(vals),
            "mean_score": round(math.fsum(vals) / len(vals), 4) if vals else None,
        }

    by_diff: dict[str, list[dict[str, Any]]] = {}
    for e in ok_entries:
        by_diff.setdefault(str(e.get("difficulty") or "unknown"), []).append(e)
    diff_summary = {
        k: {
            "n": len(v),
            "fully_accepted": sum(1 for x in v if x.get("fully_accepted")),
            "accepted": sum(1 for x in v if x.get("scientific_assessment") == "accepted"),
            "mean_rubric": round(math.fsum(float(x["rubric_score"]) for x in v) / len(v), 4),
            "mean_det": round(math.fsum(float(x["deterministic_score"]) for x in v) / len(v), 4),
        }
        for k, v in sorted(by_diff.items())
    }

    tool_items = [e["tool_call_metrics"] for e in ok_entries if isinstance(e.get("tool_call_metrics"), dict)]
    report = {
        "schema_version": "researchfactory.hep_judge_batch_report.v1",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "judge_profile": profile_name,
        "judge_model": model,
        "judge_effort": effort,
        "review_root": str(review_root),
        "solver_root": str(solver_root),
        "total_ready_tasks": total_tasks,
        "completed_count": len(entries),
        "status_counts": dict(sorted(status_counts.items())),
        "assessment_counts": dict(sorted(assessment_counts.items())),
        "fully_accepted_count": fully_accepted,
        "fully_accepted_rate": round(fully_accepted / len(ok_entries), 4) if ok_entries else None,
        "mean_rubric_score": round(math.fsum(rubric_scores) / len(rubric_scores), 4) if rubric_scores else None,
        "mean_deterministic_score": round(math.fsum(det_scores) / len(det_scores), 4) if det_scores else None,
        "needs_manual_review_tasks": needs_manual_review_tasks,
        "critical_gate_failed_tasks": critical_gate_failed_tasks,
        "consistency_audit_flagged_tasks": audit_flagged,
        "avg_duration_s": round(math.fsum(float(e.get("duration_s") or 0.0) for e in ok_entries) / len(ok_entries), 1) if ok_entries else None,
        "capability_scores": cap_summary,
        "by_difficulty": diff_summary,
        "tool_call_summary": aggregate_tool_call_metrics(tool_items) if tool_items else None,
        "entries": entries,
    }
    atomic_write_json(output_root / "judge_batch_report.json", report)
    return report


def main() -> int:
    """加载指定 Judge profile 并对目标 Solver 答卷执行并行科学评审。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review-root", type=Path, required=True, help="审校通过的 reviewed/ 目录")
    parser.add_argument("--solver-root", type=Path, required=True, help="包含 solver/ 与 scores/ 的 Solver 输出目录")
    parser.add_argument("--output-root", type=Path, help="Judge 输出目录（默认同 --solver-root）")
    parser.add_argument("--profile", default="gpt", help="config/model_profiles.json 中的配置名")
    parser.add_argument("--model", help="可选：覆盖 profile 默认模型名")
    parser.add_argument("--reasoning-effort", default="high", help="Judge 推理强度，默认 high")
    parser.add_argument("--workers", type=int, default=2, help="并发 Judge 线程数，默认 2")
    parser.add_argument("--judge-timeout", type=int, default=900, help="单题 Judge 超时秒数，默认 900")
    parser.add_argument("--limit", type=int, help="仅评审前 N 道题（小规模试实验）")
    parser.add_argument("--task", action="append", dest="tasks", help="仅评审指定任务目录名")
    parser.add_argument("--retry-failed", action="store_true", help="重跑此前状态为 failed 的评审")
    parser.add_argument("--no-proxy", action="store_true", help="显式清除 HTTP/HTTPS/ALL 代理环境变量")
    args = parser.parse_args()

    if args.workers <= 0 or args.judge_timeout <= 0:
        raise ValueError("--workers 和 --judge-timeout 必须大于 0")

    profile = load_profile(args.profile, model=args.model)
    runtime_env = profile.runtime_env()
    env_file_vals = dotenv_values(profile.env_file, interpolate=False)
    if env_file_vals.get("DEEPSEEK_CONTEXT_WINDOW") and not os.environ.get("DEEPSEEK_CONTEXT_WINDOW"):
        runtime_env["DEEPSEEK_CONTEXT_WINDOW"] = str(env_file_vals["DEEPSEEK_CONTEXT_WINDOW"]).strip()
    os.environ.update(runtime_env)
    # 始终清理 socks5h 形式的 ALL_PROXY 避免 Node undici 异常；按需全清代理。
    os.environ.pop("ALL_PROXY", None)
    os.environ.pop("all_proxy", None)
    if args.no_proxy:
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            os.environ.pop(key, None)

    review_root = args.review_root.resolve()
    solver_root = args.solver_root.resolve()
    output_root = (args.output_root or solver_root).resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    ready = discover_ready_solver_tasks(review_root, solver_root, task_names=args.tasks, limit=args.limit)

    print(json.dumps({
        **profile.public_config(),
        "reasoning_effort": args.reasoning_effort,
        "workers": args.workers,
        "judge_timeout": args.judge_timeout,
        "ready_task_count": len(ready),
        "output_root": str(output_root),
    }, ensure_ascii=False, indent=2), flush=True)

    outcomes: dict[str, dict[str, Any]] = {}
    pending = []
    for item in ready:
        name = item[0]
        status_path = output_root / "judge" / name / "judge_status.json"
        if status_path.is_file():
            prev = json.loads(status_path.read_text(encoding="utf-8"))
            if prev.get("status") == "ok" and prev.get("judge_model") == profile.model:
                outcomes[name] = prev
                continue
            if prev.get("status") == "failed" and not args.retry_failed:
                outcomes[name] = prev
                continue
        pending.append(item)

    print(f"Judge 批次启动：total={len(ready)}, resumed_ok={len(outcomes)}, pending={len(pending)}, workers={args.workers}", flush=True)
    lock = threading.Lock()
    write_judge_report(
        output_root, review_root=review_root, solver_root=solver_root,
        model=profile.model, effort=args.reasoning_effort, profile_name=profile.name,
        total_tasks=len(ready), outcomes=outcomes,
    )

    done_counter = len(outcomes)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        future_map = {
            pool.submit(
                judge_one, name, task_root, sol_dir, ev_path, eval_path, output_root,
                model=profile.model, reasoning_effort=args.reasoning_effort, judge_timeout=args.judge_timeout,
            ): name
            for name, task_root, sol_dir, ev_path, eval_path in pending
        }
        for future in as_completed(future_map):
            name = future_map[future]
            result = future.result()
            with lock:
                outcomes[name] = result
                done_counter += 1
                write_judge_report(
                    output_root, review_root=review_root, solver_root=solver_root,
                    model=profile.model, effort=args.reasoning_effort, profile_name=profile.name,
                    total_tasks=len(ready), outcomes=outcomes,
                )
                if result["status"] == "ok":
                    rev = f" manual_review={result['needs_manual_review']}(gates={len(result.get('critical_gate_failed') or [])})"
                    print(
                        f"[{done_counter}/{len(ready)}] ok: {name} "
                        f"rubric={result['rubric_score']:.3f} det={result['deterministic_score']:.3f} "
                        f"assess={result['scientific_assessment']} full={result['fully_accepted']}{rev} "
                        f"time={result['duration_s']}s",
                        flush=True,
                    )
                else:
                    print(
                        f"[{done_counter}/{len(ready)}] failed: {name} "
                        f"{result.get('error_type')}: {result.get('error', '')[:160]}",
                        flush=True,
                    )

    final_report = write_judge_report(
        output_root, review_root=review_root, solver_root=solver_root,
        model=profile.model, effort=args.reasoning_effort, profile_name=profile.name,
        total_tasks=len(ready), outcomes=outcomes,
    )
    print(f"Judge 批次完成：{final_report['status_counts']}, assessment={final_report['assessment_counts']}", flush=True)
    return 0 if final_report["status_counts"].get("failed", 0) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
