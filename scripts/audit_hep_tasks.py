"""批量审计 HEP 题包：检测题面步骤泄露、结论剧透、凑数 tool_use 与核心门控缺失。"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re
from typing import Any

from researchfactory.utils.storage import atomic_write_json

_STEP_LIST_RE = re.compile(r"(?:^|\n)\s*1\.\s+.+\n\s*2\.\s+.+\n\s*3\.\s+", re.MULTILINE)
_LIB_PRESCRIPTION_RE = re.compile(r"\b(?:pandas|numpy|scipy|python'?s\s+csv\s+module)\b", re.IGNORECASE)
_EXACT_ROW_COUNT_RE = re.compile(r"\b(?:select|keep|use)\s+(?:the\s+)?\d+\s+(?:bins|rows|points)\b", re.IGNORECASE)
_ERROR_FORMULA_RE = re.compile(r"(?:subtracted\s+in\s+quadrature|combine\s+.*in\s+quadrature|sqrt\()", re.IGNORECASE)
_STAT_SPOILER_RE = re.compile(
    r"(?:unidentified\s+under|no\s+nominal\s+sigma\s+conversion|requires?\s+calibration\s+of\s+the\s+free-break)",
    re.IGNORECASE,
)
_TRIVIAL_TOOL_USE_RE = re.compile(
    r"(?:open\s+it\s+as\s+json|confirm\s+the\s+required\s+keys|parsed\s+with\s+pandas|deliver\s+a\s+complete\s+json)",
    re.IGNORECASE,
)


def audit_task_package(task_dir: Path) -> dict[str, Any]:
    """对单个审核后题包执行静态质量与区分度风险扫描。"""
    task_info = json.loads((task_dir / "task_info.json").read_text(encoding="utf-8"))
    task_text = str(task_info.get("task", ""))
    checklist_path = task_dir / "target_study/checklist.json"
    checklist = json.loads(checklist_path.read_text(encoding="utf-8")) if checklist_path.is_file() else {}
    schema_path = task_dir / "target_study/evaluator/schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8")) if schema_path.is_file() else {}

    flags: list[str] = []
    if _STEP_LIST_RE.search(task_text):
        flags.append("procedural_step_list")
    if _LIB_PRESCRIPTION_RE.search(task_text):
        flags.append("prescribed_library")
    if _EXACT_ROW_COUNT_RE.search(task_text):
        flags.append("leaked_post_filter_row_count")
    if _ERROR_FORMULA_RE.search(task_text):
        flags.append("explicit_error_formula")
    if _STAT_SPOILER_RE.search(task_text):
        flags.append("conclusion_or_stat_spoiler")

    is_v4 = checklist.get("schema_version") == "researchfactory.hep_checklist.v4"
    caps: set[str] = set()
    has_critical = bool(checklist.get("critical_gates"))
    trivial_tool_items: list[str] = []
    bundled_judge_items: list[str] = []
    scored_critical_items: list[str] = []
    low_weight_conclusion_items: list[str] = []
    for group in checklist.get("groups", []):
        for item in group.get("items", []):
            cap = item.get("capability")
            if cap:
                caps.add(cap)
            if item.get("critical") is True:
                if is_v4:
                    scored_critical_items.append(item["id"])
                else:
                    has_critical = True
            crit_text = str(item.get("criterion", ""))
            if cap == "tool_use" and _TRIVIAL_TOOL_USE_RE.search(crit_text):
                trivial_tool_items.append(item["id"])
            if item.get("check") == "judge" and len(crit_text.split()) > 95:
                bundled_judge_items.append(item["id"])
            if not is_v4 and item.get("check") == "judge" and any(
                k in item["id"].lower() for k in ("conclusion", "interpretation", "verdict")
            ) and float(item.get("weight", 0.0)) < 0.12:
                low_weight_conclusion_items.append(item["id"])

    if "data_analysis" in caps and "tool_use" not in caps:
        flags.append("data_analysis_missing_tool_use")
    if trivial_tool_items:
        flags.append("trivial_tool_use_criterion")
    if bundled_judge_items:
        flags.append("bundled_judge_criterion")
    if scored_critical_items:
        flags.append("scored_item_has_critical_flag")
    if "knowledge_understanding" not in caps:
        flags.append("missing_knowledge_understanding")
    if not has_critical:
        flags.append("no_critical_gate")
    if low_weight_conclusion_items:
        flags.append("low_weight_conclusion_item")
    if not schema.get("consistency_checks") and len(schema.get("numeric_checks", [])) >= 2:
        flags.append("no_deterministic_consistency_check")

    return {
        "task": task_dir.parent.name,
        "schema_version": checklist.get("schema_version"),
        "difficulty": (task_info.get("hep_task") or {}).get("difficulty"),
        "primary_task_type": (task_info.get("hep_task") or {}).get("primary_task_type"),
        "capabilities": sorted(caps),
        "critical_gate_count": len(checklist.get("critical_gates") or []),
        "flags": flags,
        "trivial_tool_items": trivial_tool_items,
        "bundled_judge_items": bundled_judge_items,
        "low_weight_conclusion_items": low_weight_conclusion_items,
    }


def main() -> int:
    """扫描题包根目录并汇总各类改进风险分布。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("review_root", type=Path, help="包含各题子目录的审核根目录")
    parser.add_argument("--output", type=Path, help="输出 JSON 审计报告路径")
    args = parser.parse_args()

    rows = []
    flag_counts: Counter[str] = Counter()
    for task_dir in sorted(args.review_root.glob("*/task")):
        if not (task_dir / "task_info.json").is_file():
            continue
        row = audit_task_package(task_dir)
        rows.append(row)
        flag_counts.update(row["flags"])

    summary = {
        "total_tasks": len(rows),
        "flag_counts": dict(flag_counts.most_common()),
        "high_priority_rewrite_candidates": [
            r["task"] for r in rows
            if sum(1 for f in r["flags"] if f in {
                "procedural_step_list", "prescribed_library", "leaked_post_filter_row_count",
                "explicit_error_formula", "conclusion_or_stat_spoiler", "trivial_tool_use_criterion",
            }) >= 3
        ],
    }
    report = {"schema_version": "hep_task_audit.v1", "summary": summary, "entries": rows}
    if args.output:
        atomic_write_json(args.output, report)
        print(f"已写入：{args.output}")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
