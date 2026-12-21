"""第 0 层确定性审校快检器（0 Token）：自动完成数据哈希、泄露、输出覆盖与参考脚本复现检查。"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from researchfactory.taskgen.tasks.researchclawbench.contract import CONTRACT
from researchfactory.taskgen.tasks.researchclawbench.hep_rubric import (
    ATOMIC_GATE_SCHEMA,
    CAPABILITY_SCHEMAS,
    MAX_ATOMIC_JUDGE_WORDS,
    rubric_enabled,
    rubric_path,
)
from researchfactory.utils.storage import atomic_write_json

PRECHECK_NAME = "review_precheck.json"
PRECHECK_SCHEMA = "researchfactory.hep_review_precheck.v1"

# 与 scripts/audit_hep_tasks.py 对齐的静态题面与评分风险正则。
_STEP_LIST_RE = re.compile(r"(?:^|\n)\s*1\.\s+.+\n\s*2\.\s+.+\n\s*3\.\s+", re.MULTILINE)
_LIB_PRESCRIPTION_RE = re.compile(
    r"\b(?:pandas|numpy|scipy|uproot|pyroot|python'?s\s+csv\s+module)\b",
    re.IGNORECASE,
)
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
_ANSWER_PAGE_URL_RE = re.compile(
    r"(?:journals\.aps\.org|sciencedirect\.com|doi\.org/|ams02\.space/publications/\d+)",
    re.IGNORECASE,
)


def _sha256_file(path: Path) -> str:
    """流式计算文件 SHA-256。"""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _check_provenance_and_data(
    task_root: Path,
    paper_cache: Path | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """校验数据文件 SHA-256、与官方缓存字节一致性及公开溯源中的答卷页面链接。"""
    hard: list[dict[str, Any]] = []
    advisory: list[dict[str, Any]] = []
    facts: dict[str, Any] = {
        "csv_files": 0,
        "csv_hash_verified": 0,
        "csv_cache_matched": 0,
        "root_files": 0,
        "root_hash_verified": 0,
        "root_cache_matched": 0,
    }

    data_dir = task_root / "data"
    if not data_dir.is_dir():
        return hard, advisory, facts

    cache_hashes: dict[str, str] = {}
    if paper_cache is not None and (paper_cache / "sources").is_dir():
        for src in sorted((paper_cache / "sources").iterdir()):
            if src.is_file():
                cache_hashes[_sha256_file(src)] = src.name

    prov_path = data_dir / "source_provenance.json"
    prov_entries: dict[str, dict[str, Any]] = {}
    if prov_path.is_file():
        prov = json.loads(prov_path.read_text(encoding="utf-8"))
        for entry in prov.get("files", []):
            rel = str(entry.get("path") or "").lstrip("./")
            prov_entries[rel] = entry
            url = str(entry.get("source_url") or "")
            if _ANSWER_PAGE_URL_RE.search(url):
                advisory.append({
                    "code": "provenance_publication_page_url",
                    "location": "data/source_provenance.json",
                    "message": f"source_url 指向可能含结论的出版物页面而非纯数据直链：{url}",
                })

    data_files = sorted(
        p for p in data_dir.rglob("*")
        if p.is_file() and p.suffix.lower() in {".csv", ".tsv", ".root"}
    )
    for data_file in data_files:
        is_root = data_file.suffix.lower() == ".root"
        prefix = "root" if is_root else "csv"
        facts[f"{prefix}_files"] += 1
        actual_sha = _sha256_file(data_file)
        rel_in_data = data_file.relative_to(data_dir).as_posix()
        rel_with_data = f"data/{rel_in_data}"
        entry = prov_entries.get(rel_with_data) or prov_entries.get(rel_in_data)
        if entry is None:
            hard.append({
                "code": "provenance_missing_data" if is_root else "provenance_missing_csv",
                "location": rel_with_data,
                "message": f"source_provenance.json 缺少数据文件记录：{rel_with_data}",
            })
        elif str(entry.get("sha256") or "").lower() != actual_sha:
            hard.append({
                "code": "provenance_sha256_mismatch",
                "location": rel_with_data,
                "message": f"数据文件 SHA-256 与 source_provenance.json 不一致：{rel_in_data}",
            })
        else:
            facts[f"{prefix}_hash_verified"] += 1
        if cache_hashes and actual_sha in cache_hashes:
            facts[f"{prefix}_cache_matched"] += 1
        elif cache_hashes:
            advisory.append({
                "code": "root_not_byte_identical_to_cache" if is_root else "csv_not_byte_identical_to_cache",
                "location": rel_with_data,
                "message": f"数据文件 {rel_in_data} 与 _paper_cache/sources/ 原始字节不同（可能做了裁切或对象筛选），需核查转换正确性。",
            })
    return hard, advisory, facts


def _check_evaluator_and_reference(
    task_root: Path,
    *,
    script_timeout: int = 120,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """检查 evaluator 契约完整度、字段覆盖、冗余检验以及参考脚本可执行复现。"""
    hard: list[dict[str, Any]] = []
    advisory: list[dict[str, Any]] = []
    evaluator_dir = task_root / "target_study/evaluator"
    schema_path = evaluator_dir / "schema.json"
    ref_path = evaluator_dir / "reference.json"
    facts: dict[str, Any] = {
        "numeric_checks": 0,
        "consistency_checks": 0,
        "distinct_value_checks": 0,
        "reference_scripts_found": [],
        "reference_scripts_ok": [],
    }
    if not schema_path.is_file() or not ref_path.is_file():
        return hard, advisory, facts

    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    ref = json.loads(ref_path.read_text(encoding="utf-8"))
    numeric_checks = list(schema.get("numeric_checks") or [])
    consistency_checks = list(schema.get("consistency_checks") or [])
    distinct_checks = list(schema.get("distinct_value_checks") or [])
    facts["numeric_checks"] = len(numeric_checks)
    facts["consistency_checks"] = len(consistency_checks)
    facts["distinct_value_checks"] = len(distinct_checks)

    # 1. JSON required_outputs 是否漏写 required_keys。
    for output in schema.get("required_outputs") or []:
        if output.get("format") == "json" and not output.get("required_keys"):
            hard.append({
                "code": "json_output_missing_required_keys",
                "location": "target_study/evaluator/schema.json",
                "message": f"JSON 输出 {output.get('path')} 未声明 required_keys，需补齐必交字段契约。",
            })

    # 2. reference.json 中的键值与 numeric_checks 对齐情况（schema.json 使用 reference 字段）。
    ref_values = ref.get("values") or {}
    used_ref_keys = {
        str(c.get("reference") or c.get("reference_key"))
        for c in numeric_checks
        if c.get("reference") or c.get("reference_key")
    }
    unused_ref_keys = sorted(set(ref_values) - used_ref_keys)
    if unused_ref_keys:
        advisory.append({
            "code": "unused_reference_values",
            "location": "target_study/evaluator/reference.json",
            "message": f"reference.json 中存在未被 numeric_checks 引用的参考键：{', '.join(unused_ref_keys[:8])}",
        })

    # 3. 过多恒成立 non_negative 检验提示（实证中 Reviewer 高频精简点）。
    non_neg_count = sum(1 for c in consistency_checks if c.get("op") == "non_negative")
    if non_neg_count >= 4 and non_neg_count >= len(consistency_checks) * 0.4:
        advisory.append({
            "code": "excessive_non_negative_checks",
            "location": "target_study/evaluator/schema.json",
            "message": f"consistency_checks 中包含 {non_neg_count}/{len(consistency_checks)} 项 non_negative 检验，建议核查是否存在灌水项并优先保留关键科学关系检验。",
        })
    if len(numeric_checks) >= 2 and not consistency_checks:
        advisory.append({
            "code": "no_deterministic_consistency_check",
            "location": "target_study/evaluator/schema.json",
            "message": "存在多项数值检验但未配置任何 consistency_checks。",
        })

    # 4. 在隔离临时目录试跑 evaluator/*.py，确认参考脚本不依赖私有硬编码且可退出 0。
    py_scripts = sorted(p for p in evaluator_dir.glob("*.py") if p.is_file())
    facts["reference_scripts_found"] = [p.name for p in py_scripts]
    if py_scripts:
        with tempfile.TemporaryDirectory(prefix="hep-precheck-") as tmp:
            tmp_task = Path(tmp) / "task"
            shutil.copytree(task_root, tmp_task)
            for script in py_scripts:
                copied = tmp_task / "target_study/evaluator" / script.name
                try:
                    proc = subprocess.run(
                        [sys.executable, str(copied)],
                        cwd=str(tmp_task),
                        capture_output=True,
                        text=True,
                        timeout=script_timeout,
                        check=False,
                    )
                    if (
                        proc.returncode != 0
                        and "No module named 'ROOT'" in (proc.stderr or "")
                        and shutil.which("docker")
                    ):
                        import os as _os

                        image = (_os.environ.get("HEP_ROOT_SANDBOX_IMAGE") or "hep-root-sandbox:latest").strip()
                        proc = subprocess.run(
                            [
                                "docker", "run", "--rm", "--network", "none",
                                "-v", f"{tmp_task}:/work", "-w", "/work",
                                image, "python3", f"target_study/evaluator/{script.name}",
                            ],
                            capture_output=True,
                            text=True,
                            timeout=script_timeout,
                            check=False,
                        )
                except subprocess.TimeoutExpired:
                    hard.append({
                        "code": "reference_script_timeout",
                        "location": f"target_study/evaluator/{script.name}",
                        "message": f"参考脚本 {script.name} 在 {script_timeout}s 内超时。",
                    })
                    continue
                if proc.returncode != 0:
                    err_tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-3:]
                    advisory.append({
                        "code": "reference_script_nonzero_exit",
                        "location": f"target_study/evaluator/{script.name}",
                        "message": f"参考脚本 {script.name} 无参直接运行退出码 {proc.returncode}（可能需 CLI 参数或存在脚本 bug）：{' | '.join(err_tail)}",
                    })
                else:
                    facts["reference_scripts_ok"].append(script.name)
    return hard, advisory, facts


def _check_prompt_and_checklist(task_root: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """执行题面泄露与 checklist 能力/权重/核心门控的静态快检。"""
    hard: list[dict[str, Any]] = []
    advisory: list[dict[str, Any]] = []
    facts: dict[str, Any] = {}

    ti_path = task_root / "task_info.json"
    cl_path = task_root / "target_study/checklist.json"
    if not ti_path.is_file() or not cl_path.is_file():
        return hard, advisory, facts

    ti = json.loads(ti_path.read_text(encoding="utf-8"))
    cl = json.loads(cl_path.read_text(encoding="utf-8"))
    task_text = str(ti.get("task") or "")
    facts["task_text_chars"] = len(task_text)
    is_v4 = rubric_enabled(task_root) and cl.get("schema_version") == ATOMIC_GATE_SCHEMA
    facts["is_v3_rubric"] = rubric_enabled(task_root) and cl.get("schema_version") in CAPABILITY_SCHEMAS
    facts["is_v4_atomic_rubric"] = is_v4

    prompt_patterns = (
        ("procedural_step_list", _STEP_LIST_RE, "题面包含编号步骤列表，可能泄露求解流程。"),
        ("prescribed_library", _LIB_PRESCRIPTION_RE, "题面指定了具体编程库名。"),
        ("leaked_post_filter_row_count", _EXACT_ROW_COUNT_RE, "题面泄露了筛选后的精确行数/bin 数。"),
        ("explicit_error_formula", _ERROR_FORMULA_RE, "题面显式写出了标准误差合成公式。"),
        ("conclusion_or_stat_spoiler", _STAT_SPOILER_RE, "题面可能包含统计检验限制或结论剧透。"),
    )
    for code, pattern, msg in prompt_patterns:
        if pattern.search(task_text):
            hard.append({"code": code, "location": "task_info.json", "message": msg})

    caps: set[str] = set()
    has_critical = bool(cl.get("critical_gates"))
    model_inv_items: list[str] = []
    for group in cl.get("groups", []):
        for item in group.get("items", []):
            iid = str(item.get("id") or "")
            cap = str(item.get("capability") or "")
            crit = str(item.get("criterion") or "")
            chk = str(item.get("check") or "")
            if cap:
                caps.add(cap)
            if item.get("critical") is True:
                if is_v4:
                    hard.append({
                        "code": "scored_item_has_critical_flag",
                        "location": f"target_study/checklist.json#{iid}",
                        "message": f"v4 计分小项 {iid} 不应携带 critical 属性，核心门控须移入顶层 critical_gates。",
                    })
                else:
                    has_critical = True
            if cap == "tool_use" and _TRIVIAL_TOOL_USE_RE.search(crit):
                hard.append({
                    "code": "trivial_tool_use_criterion",
                    "location": f"target_study/checklist.json#{iid}",
                    "message": f"tool_use 项 {iid} 疑似凑数检查（仅查 JSON 键或库解析）。",
                })
            if chk == "judge" and is_v4 and len(crit.split()) > MAX_ATOMIC_JUDGE_WORDS:
                hard.append({
                    "code": "bundled_judge_criterion",
                    "location": f"target_study/checklist.json#{iid}",
                    "message": f"v4 judge 小项 {iid} 词数过多（{len(crit.split())} > {MAX_ATOMIC_JUDGE_WORDS}），需解耦为独立原子小项。",
                })
            if not is_v4 and chk == "judge" and any(k in iid.lower() for k in ("conclusion", "interpretation", "verdict")):
                if float(item.get("weight") or 0.0) < 0.12:
                    advisory.append({
                        "code": "low_weight_conclusion_item",
                        "location": f"target_study/checklist.json#{iid}",
                        "message": f"结论/解释项 {iid} 权重偏低（{item.get('weight')} < 0.12）。",
                    })
            # 实证显示 Reviewer 最高频的纠偏之一是 model_invocation 错标在普通拟合项上。
            if cap == "model_invocation" and chk not in {"judge"} and not chk.startswith(("consistency:", "distinct:")):
                model_inv_items.append(iid)

    facts["capabilities"] = sorted(caps)
    facts["has_critical_gate"] = has_critical
    if "data_analysis" in caps and "tool_use" not in caps:
        hard.append({
            "code": "data_analysis_missing_tool_use",
            "location": "target_study/checklist.json",
            "message": "包含 data_analysis 能力但缺少实质性 tool_use 评分项。",
        })
    if not has_critical:
        hard.append({
            "code": "no_critical_gate",
            "location": "target_study/checklist.json",
            "message": "评分清单缺少核心门控（v4 需配置顶层 critical_gates）。",
        })
    if model_inv_items:
        advisory.append({
            "code": "suspect_model_invocation_on_numeric_fit",
            "location": "target_study/checklist.json",
            "message": f"以下数值检验项标为 model_invocation，请核查是否应为 data_analysis：{', '.join(model_inv_items[:8])}",
        })
    if "knowledge_understanding" not in caps:
        advisory.append({
            "code": "missing_knowledge_understanding",
            "location": "target_study/checklist.json",
            "message": "任务未覆盖 knowledge_understanding（若为纯数值/设计专题且无自然前置物理判定则可保留）。",
        })
    return hard, advisory, facts


def run_review_precheck(
    workspace: Path,
    *,
    source_task_root: Path | None = None,
    hidden_leaks: list[str] | None = None,
    script_timeout: int = 120,
) -> dict[str, Any]:
    """对 staged review workspace 执行第 0 层确定性快检并写入 review_precheck.json。"""
    task_root = workspace / "task"
    require_hep_package = source_task_root is not None and rubric_enabled(source_task_root)
    validation = CONTRACT.validate(task_root, require_hep_package=require_hep_package)

    hard_issues: list[dict[str, Any]] = [
        {"code": f"contract:{issue.code}", "location": "task/", "message": issue.message}
        for issue in validation.errors
    ]
    advisory_flags: list[dict[str, Any]] = [
        {"code": f"contract_warn:{issue.code}", "location": "task/", "message": issue.message}
        for issue in validation.warnings
    ]
    for leak in hidden_leaks or []:
        hard_issues.append({
            "code": "hep_answer_key_leak",
            "location": "public/",
            "message": f"隐藏评测器键泄露到公开文件：{leak}",
        })

    paper_cache = workspace / "_paper_cache" if (workspace / "_paper_cache").is_dir() else None
    d_hard, d_adv, d_facts = _check_provenance_and_data(task_root, paper_cache)
    e_hard, e_adv, e_facts = _check_evaluator_and_reference(task_root, script_timeout=script_timeout)
    p_hard, p_adv, p_facts = _check_prompt_and_checklist(task_root)

    hard_issues.extend(d_hard + e_hard + p_hard)
    advisory_flags.extend(d_adv + e_adv + p_adv)

    # 仅在需要重算/改写参考脚本或存在数据不一致/合同错误时建议直接升级深审。
    escalate_codes = {
        "provenance_sha256_mismatch",
        "provenance_missing_csv",
        "reference_script_timeout",
        "hep_answer_key_leak",
    }
    recommend_escalate = any(
        issue["code"].startswith("contract:") or issue["code"] in escalate_codes
        for issue in hard_issues
    )
    report = {
        "schema_version": PRECHECK_SCHEMA,
        "contract_ok": validation.ok,
        "hard_issue_count": len(hard_issues),
        "advisory_flag_count": len(advisory_flags),
        "recommend_escalate": recommend_escalate,
        "hard_issues": hard_issues,
        "advisory_flags": advisory_flags,
        "verified_facts": {
            "data": d_facts,
            "evaluator": e_facts,
            "prompt_and_checklist": p_facts,
        },
    }
    atomic_write_json(workspace / PRECHECK_NAME, report)
    return report
