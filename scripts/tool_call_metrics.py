"""统计单份 Solver 轨迹或整批评测目录的工具调用次数与成功率。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from researchfactory.taskgen.tasks.researchclawbench.hep_trace_metrics import (
    aggregate_tool_call_metrics,
    compute_tool_call_metrics,
)
from researchfactory.utils.storage import atomic_write_json


TRACE_NAME = "deepseek_harness_events.jsonl"


def _resolve_final_trace(solver_task_dir: Path) -> Path | None:
    """定位某道题最终完成尝试对应的完整事件轨迹文件。"""
    meta_path = solver_task_dir / "_meta.json"
    if not meta_path.is_file():
        return None
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if meta.get("status") != "ok":
        return None
    events_path = Path(meta["events_path"])
    if events_path.is_file():
        return events_path
    workspace = Path(meta["workspace"])
    relative = events_path.relative_to(workspace)
    candidate = solver_task_dir / "attempts" / workspace.name / relative
    if not candidate.is_file():
        raise FileNotFoundError(f"cannot locate trace file for {solver_task_dir.name}: {candidate}")
    return candidate


def analyze_batch(run_dir: Path) -> dict[str, Any]:
    """扫描评测批次的 solver/ 目录并输出逐题及汇总工具调用统计。"""
    solver_root = run_dir / "solver"
    if not solver_root.is_dir():
        raise FileNotFoundError(f"solver directory not found: {solver_root}")
    entries: list[dict[str, Any]] = []
    missing: list[str] = []
    for task_dir in sorted(p for p in solver_root.iterdir() if p.is_dir()):
        trace = _resolve_final_trace(task_dir)
        if trace is None:
            missing.append(task_dir.name)
            continue
        metrics = compute_tool_call_metrics(trace)
        entries.append({"task": task_dir.name, **metrics})
    return {
        "schema_version": "hep_batch_tool_call_metrics.v1",
        "run_dir": str(run_dir.resolve()),
        "tasks_without_completed_trace": missing,
        "summary": aggregate_tool_call_metrics(entries),
        "entries": entries,
    }


def main() -> int:
    """支持单份轨迹 JSONL 或整个批次目录。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", type=Path, help="单个轨迹 JSONL 文件，或包含 solver/ 的评测批次目录")
    parser.add_argument("--output", type=Path, help="可选：将结果写入 JSON 文件")
    args = parser.parse_args()
    target = args.target.resolve()
    if target.is_file():
        report: dict[str, Any] = compute_tool_call_metrics(target)
    elif target.is_dir():
        report = analyze_batch(target)
    else:
        raise FileNotFoundError(f"target not found: {target}")
    if args.output:
        atomic_write_json(args.output, report)
        summary = report.get("summary", report)
        print(f"已写入：{args.output}")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
