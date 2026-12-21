"""读取两层评分清单，并用小项的权重计算各组得分。"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from pathlib import Path, PurePosixPath
from typing import Any

SCHEMA = "researchfactory.hep_checklist.v2"
CAPABILITY_SCHEMA = "researchfactory.hep_checklist.v3"
ATOMIC_GATE_SCHEMA = "researchfactory.hep_checklist.v4"
CAPABILITY_SCHEMAS = (CAPABILITY_SCHEMA, ATOMIC_GATE_SCHEMA)
GATE_CATEGORIES = ("theory", "steps", "method")
MAX_ATOMIC_JUDGE_WORDS = 95
CAPABILITIES = (
    "knowledge_understanding", "task_planning", "hypothesis_generation",
    "analysis_design", "tool_use", "model_invocation", "physical_consistency", "data_analysis",
)
PACKAGE_METADATA = "package_contract.json"
_IDENTIFIER = re.compile(r"[a-z][a-z0-9_-]*")


def _text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or "PLACEHOLDER_" in value:
        raise ValueError(f"{label} must be non-empty text")
    return value


def _id(value: Any, seen: set[str]) -> str:
    name = _text(value, "id")
    if not _IDENTIFIER.fullmatch(name) or name in seen:
        raise ValueError(f"invalid or duplicate rubric id: {name!r}")
    seen.add(name)
    return name


def _weight(value: Any, label: str) -> float:
    if type(value) not in (int, float) or not 0 < value <= 1:
        raise ValueError(f"{label}.weight must be a number greater than 0 and at most 1")
    return float(value)


def _rows(value: Any, label: str) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not value or any(not isinstance(row, dict) for row in value):
        raise ValueError(f"{label} must be a non-empty array of objects")
    return value


def normalize_output_path(value: Any) -> str | None:
    """为评分规格和清单生成一致的输出路径。"""
    text = str(value or "").strip().replace("\\", "/")
    if not text:
        return None
    path = PurePosixPath(text)
    if path.is_absolute() or ".." in path.parts or not path.parts or path.parts[0] == "task":
        return None
    return path.as_posix()


def validate_critical_gates(
    value: Any,
    *,
    outputs: set[str],
    seen: set[str],
    required: bool = False,
) -> list[dict[str, Any]]:
    """校验与分数解耦的核心理论/步骤/方法门控列表。"""
    if value is None:
        if required:
            raise ValueError("v4 checklist requires a non-empty top-level critical_gates array")
        return []
    gates = _rows(value, "critical_gates")
    if len(gates) > 6:
        raise ValueError("critical_gates must contain at most 6 core gates per task")
    validated: list[dict[str, Any]] = []
    for gate in gates:
        extra = set(gate) - {"id", "category", "criterion", "output"}
        if extra:
            raise ValueError(f"critical_gates entry has unsupported fields: {', '.join(sorted(extra))}")
        gate_id = _id(gate.get("id"), seen)
        category = _text(gate.get("category"), f"{gate_id}.category")
        if category not in GATE_CATEGORIES:
            raise ValueError(f"{gate_id}.category must be one of {GATE_CATEGORIES}")
        criterion = _text(gate.get("criterion"), f"{gate_id}.criterion")
        entry: dict[str, Any] = {"id": gate_id, "category": category, "criterion": criterion}
        if "output" in gate:
            out_name = _text(gate.get("output"), f"{gate_id}.output")
            if f"required_output:{out_name}" not in outputs:
                raise ValueError(f"{gate_id}.output must identify one declared Solver output")
            entry["output"] = out_name
        validated.append(entry)
    return validated


def validate_rubric_bundle(value: Any, evaluator: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """校验小项权重与核心门控，返回 (groups, critical_gates)。"""
    allowed_schemas = (SCHEMA, *CAPABILITY_SCHEMAS)
    if not isinstance(value, dict) or value.get("schema_version") not in allowed_schemas:
        raise ValueError(f"checklist schema_version must be one of {allowed_schemas}")
    schema_ver = value["schema_version"]
    capability_rubric = schema_ver in CAPABILITY_SCHEMAS
    is_v4 = schema_ver == ATOMIC_GATE_SCHEMA
    groups = _rows(value.get("groups"), "groups")
    numeric = [f"numeric:{check['name']}" for check in evaluator.get("numeric_checks", [])]
    consistency = [f"consistency:{check['name']}" for check in evaluator.get("consistency_checks", [])]
    distinct = [f"distinct:{check['name']}" for check in evaluator.get("distinct_value_checks", [])]
    if (not numeric and not capability_rubric) or len(numeric) != len(set(numeric)):
        raise ValueError("the evaluator must have uniquely named numeric checks")
    if len(consistency) != len(set(consistency)):
        raise ValueError("the evaluator must have uniquely named consistency checks")
    if len(distinct) != len(set(distinct)):
        raise ValueError("the evaluator must have uniquely named distinct value checks")
    outputs = {f"required_output:{normalize_output_path(output['path'])}"
               for output in evaluator["required_outputs"]}
    allowed = set(numeric) | set(consistency) | set(distinct) | set(outputs)
    seen: set[str] = set()
    automatic: Counter[str] = Counter()
    group_weights = []
    for group in groups:
        name = _id(group.get("id"), seen)
        _text(group.get("title"), f"{name}.title")
        group_weights.append(_weight(group.get("weight"), name))
        items = _rows(group.get("items"), f"{name}.items")
        item_weights = []
        for item in items:
            item_id = _id(item.get("id"), seen)
            criterion = _text(item.get("criterion"), f"{item_id}.criterion")
            item_weights.append(_weight(item.get("weight"), item_id))
            check = _text(item.get("check"), f"{item_id}.check")
            if "critical" in item:
                if is_v4:
                    raise ValueError(
                        f"{item_id}: v4 scored items must not carry 'critical'; declare decoupled gates in top-level critical_gates"
                    )
                if type(item["critical"]) is not bool:
                    raise ValueError(f"{item_id}.critical must be a boolean")
            if "capability" in item and (not capability_rubric or item["capability"] not in CAPABILITIES):
                raise ValueError(f"{item_id}.capability must identify a benchmark capability")
            if "capability" in item and check.startswith("required_output:"):
                raise ValueError(f"{item_id}: file presence alone does not assess a capability")
            trace = item.get("evidence") == "trace"
            if "evidence" in item and (not trace or check != "judge" or "capability" not in item):
                raise ValueError(f'{item_id}: "evidence": "trace" requires "check": "judge" and a capability')
            if check == "judge":
                if (not trace or "output" in item) and f"required_output:{item.get('output')}" not in outputs:
                    raise ValueError(f"{item_id}.output must identify one declared Solver output")
                if is_v4 and len(criterion.split()) > MAX_ATOMIC_JUDGE_WORDS:
                    raise ValueError(
                        f"{item_id}: v4 atomic judge criterion has {len(criterion.split())} words (> {MAX_ATOMIC_JUDGE_WORDS}); decouple into separate atomic items"
                    )
            elif check in allowed:
                automatic[check] += 1
            else:
                raise ValueError(f"{item_id} points to an unknown check: {check}")
        if not math.isclose(math.fsum(item_weights), group_weights[-1], abs_tol=1e-8):
            raise ValueError(f"{name} child weights must sum to the group weight")
    if not math.isclose(math.fsum(group_weights), 1.0, abs_tol=1e-8):
        raise ValueError("group weights must sum to 1.0")
    invalid = sorted({name for name in numeric if automatic[name] != 1} | {
        name for name, count in automatic.items() if count > 1
    })
    if invalid:
        raise ValueError(f"each numeric check must be scored exactly once and other checks at most once: {', '.join(invalid)}")
    if capability_rubric and not rubric_capabilities(groups):
        raise ValueError("a capability rubric must contain scored capability items")
    if not numeric and not any(
        item["check"] == "judge" and "capability" in item for group in groups for item in group["items"]
    ):
        raise ValueError("a rubric without numeric checks needs capability evidence assessed by Judge")
    critical_gates = validate_critical_gates(
        value.get("critical_gates"),
        outputs=outputs,
        seen=seen,
        required=is_v4,
    )
    return groups, critical_gates


def validate_rubric(value: Any, evaluator: dict[str, Any]) -> list[dict[str, Any]]:
    """小项占整题的比例，组权重等于组内小项之和。"""
    groups, _gates = validate_rubric_bundle(value, evaluator)
    return groups


def rubric_capabilities(groups: list[dict[str, Any]]) -> list[str]:
    """从实际评分小项提取能力，单题同一能力只计一次。"""
    present = {item.get("capability") for group in groups for item in group["items"]}
    return [name for name in CAPABILITIES if name in present]


def task_capabilities(root: Path) -> list[str]:
    """读取已校验题包的能力标注。旧题包没有能力标注。"""
    if not rubric_enabled(root):
        return []
    rubric = json.loads(rubric_path(root).read_text(encoding="utf-8"))
    return rubric_capabilities(rubric["groups"]) if rubric["schema_version"] in CAPABILITY_SCHEMAS else []


def capability_scores(groups: list[dict[str, Any]]) -> dict[str, float]:
    """按本题内同一能力的评分小项权重归一化。"""
    items_by_capability: dict[str, list[dict[str, Any]]] = {}
    for group in groups:
        for item in group["items"]:
            if "capability" in item:
                items_by_capability.setdefault(item["capability"], []).append(item)
    return {
        name: math.fsum(item["earned"] for item in items) / math.fsum(item["weight"] for item in items)
        for name, items in items_by_capability.items()
    }


def scored_groups(groups: list[dict[str, Any]], outcomes: dict[str, bool]) -> list[dict[str, Any]]:
    """小项通过时给足权重，再汇总每组和整题。"""
    result = []
    for group in groups:
        items = [{**item, "passed": outcomes[item["id"]], "earned": item["weight"] if outcomes[item["id"]] else 0.0}
                 for item in group["items"]]
        result.append({**group, "items": items, "earned": math.fsum(item["earned"] for item in items)})
    return result


def critical_failures(groups: list[dict[str, Any]]) -> list[str]:
    """返回已标记为 critical=True 且未通过的评分项 ID。"""
    return [
        item["id"]
        for group in groups
        for item in group["items"]
        if item.get("critical") is True and not item.get("passed", False)
    ]


def rubric_path(root: Path) -> Path:
    return root / "target_study/checklist.json"


def rubric_enabled(root: Path) -> bool:
    return (root / "target_study" / PACKAGE_METADATA).is_file()
