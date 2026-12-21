"""使用 DeepSeek Harness 独立审核任务，合并科学意见与程序合同检查。"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any, Iterator

from researchfactory.taskgen.core.registry import register_review_type
from researchfactory.taskgen.core.types import PreparedTaskWorkspace, ReviewType
from researchfactory.taskgen.tasks.researchclawbench.contract import CONTRACT
from researchfactory.taskgen.tasks.researchclawbench.hep_review_precheck import (
    PRECHECK_NAME,
    run_review_precheck,
)
from researchfactory.taskgen.tasks.researchclawbench.hep_rubric import (
    CAPABILITY_SCHEMAS, PACKAGE_METADATA, rubric_enabled, rubric_path,
)
from researchfactory.utils.storage import atomic_write_json


SKILL_NAME = "researchfactory-hep-reviewer"
DEFAULT_SKILL_PATH = Path(__file__).with_name("reviewer_SKILL.md")
TRIAGE_SKILL_NAME = "researchfactory-hep-reviewer-triage"
DEFAULT_TRIAGE_SKILL_PATH = Path(__file__).with_name("reviewer_triage_SKILL.md")
REPORT_NAME = "hep_review_report.json"
REPORT_SCHEMA = "researchfactory.hep_review.v2"
SCIENTIFIC_REPORT_NAME = "scientific_review.json"
SCIENTIFIC_SCHEMA = "researchfactory.hep_scientific_review.v1"
TRIAGE_REPORT_NAME = "review_triage.json"
TRIAGE_SCHEMA = "researchfactory.hep_review_triage.v1"
SCIENTIFIC_CHECKS = (
    "paper_identity", "data_provenance", "units_binning", "uncertainties",
    "evaluability", "public_hidden_boundary", "scientific_validity",
)


def read_review_triage(workspace: Path) -> dict[str, Any]:
    """读取并严格校验第 1 层初筛分诊报告 review_triage.json。"""
    report = json.loads((workspace / TRIAGE_REPORT_NAME).read_text(encoding="utf-8"))
    if not isinstance(report, dict) or report.get("schema_version") != TRIAGE_SCHEMA:
        raise ValueError("初筛分诊报告 schema_version 不符")
    decision = report.get("decision")
    confidence = report.get("confidence")
    if decision not in {"pass", "minor_fix", "escalate"}:
        raise ValueError(f"初筛分诊报告 decision 非法：{decision!r}")
    if confidence not in {"high", "medium", "low"}:
        raise ValueError(f"初筛分诊报告 confidence 非法：{confidence!r}")
    if not isinstance(report.get("issues"), list):
        raise ValueError("初筛分诊报告缺少 issues 列表")
    if not isinstance(report.get("repairs_applied"), list):
        raise ValueError("初筛分诊报告缺少 repairs_applied 列表")
    if not isinstance(report.get("escalation_reasons"), list):
        raise ValueError("初筛分诊报告缺少 escalation_reasons 列表")
    if not str(report.get("summary") or "").strip():
        raise ValueError("初筛分诊报告缺少 summary")
    if decision == "escalate" and not report["escalation_reasons"] and confidence == "high":
        raise ValueError("escalate 决策必须给出 escalation_reasons 或标注非 high 置信度")
    return report


def read_scientific_review(workspace: Path, *, capability_rubric: bool = False) -> dict[str, Any]:
    """要求独立 Agent 的逐项科学审核，缺失时直接失败。"""
    report = json.loads((workspace / SCIENTIFIC_REPORT_NAME).read_text(encoding="utf-8"))
    if report["schema_version"] != SCIENTIFIC_SCHEMA:
        raise ValueError("科学审核报告 schema_version 不符")
    if report["status"] not in {"accepted", "repaired", "failed"} or not report["summary"].strip():
        raise ValueError("科学审核报告缺少有效状态或总结")
    expected = SCIENTIFIC_CHECKS + (("capability_evidence",) if capability_rubric else ())
    if tuple(check["name"] for check in report["checks"]) != expected:
        raise ValueError(f"科学审核报告必须覆盖规定的检查：{', '.join(expected)}")
    for check in report["checks"]:
        if check["assessment"] not in {"pass", "concern", "fail"} or not check["evidence"].strip():
            raise ValueError("科学审核必须记录每项判断和文件证据")
    if report["status"] != "failed" and any(check["assessment"] == "fail" for check in report["checks"]):
        raise ValueError("存在失败的科学检查，审核状态必须为 failed")
    if capability_rubric and report["status"] != "failed" and report["checks"][-1]["assessment"] != "pass":
        raise ValueError("通过审核的能力评分项必须有可观察的证据")
    return report


def _json_strings(value: Any) -> Iterator[str]:
    """读取 JSON 解码后的文本，保留字符串里的真实换行。"""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        yield from value
        for item in value.values():
            yield from _json_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _json_strings(item)


def _hidden_key_leaks(task_root: Path) -> list[str]:
    """检查 evaluator 内部键名是否进入 Solver 可见文本。"""
    evaluator = task_root / "target_study" / "evaluator"
    reference_path = evaluator / "reference.json"
    schema_path = evaluator / "schema.json"
    if not reference_path.is_file() or not schema_path.is_file():
        return []
    reference = json.loads(reference_path.read_text(encoding="utf-8"))
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    keys = {
        str(key)
        for key in (reference.get("values") or {})
        if len(str(key)) >= 6 or "_" in str(key)
    }
    keys.update(
        str(item.get("name"))
        for item in (schema.get("numeric_checks") or [])
        if isinstance(item, dict) and str(item.get("name") or "").strip()
    )
    # 提交格式中的字段名需要告知 Solver；这些名称属于公开输出合同。
    public_fields = {
        str(key) for output in schema.get("required_outputs", [])
        for key in output.get("required_keys", [])
    }
    public_fields.update(
        str(item["json_pointer"]).rsplit("/", 1)[-1].replace("~1", "/").replace("~0", "~")
        for item in schema.get("numeric_checks", []) if item.get("json_pointer")
    )
    keys.difference_update(public_fields)
    if not keys:
        return []
    with tempfile.TemporaryDirectory(prefix="hep-review-public-") as directory:
        public_root = Path(directory) / "public"
        CONTRACT.export_public(task_root, public_root)
        leaks: list[str] = []
        for path in public_root.rglob("*"):
            if not path.is_file():
                continue
            try:
                text = path.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                continue
            if path.suffix.lower() == ".json":
                text = "\n".join(_json_strings(json.loads(text)))
            for key in sorted(keys):
                if re.search(r"(?<!\w)" + re.escape(key) + r"(?!\w)", text):
                    leaks.append(f"{key} in {path.relative_to(public_root).as_posix()}")
        return leaks


def _resolve_skill_path(skill_path: Path | None) -> Path:
    path = (skill_path or DEFAULT_SKILL_PATH).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"HEP Reviewer skill not found: {path}")
    return path


def _resolve_triage_skill_path(skill_path: Path | None) -> Path:
    path = (skill_path or DEFAULT_TRIAGE_SKILL_PATH).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"HEP Reviewer triage skill not found: {path}")
    return path


def build_entry_prompt(task_id: str, *, skill_name: str = SKILL_NAME) -> str:
    """构造 Reviewer 的入口提示。"""
    return f"""/{skill_name}

Independently review the staged ResearchClawBench task `{task_id}`.
Check the HEP data contract, source provenance, units, binning, statistical and
systematic uncertainties, hidden evaluator contract, public/hidden boundary,
and whether the public inputs can support the stated task. Repair only concrete
issues that are allowed by this skill. Leave the task package in a valid state
or record the failed checks in the review report.
"""


def build_triage_entry_prompt(task_id: str, *, skill_name: str = TRIAGE_SKILL_NAME) -> str:
    """构造第 1 层递进初筛分诊的入口提示。"""
    return f"""/{skill_name}

Run Stage 1 triage on the staged ResearchClawBench task `{task_id}`.
Read `{PRECHECK_NAME}` first, then perform the fast black-box solvability,
evaluator coverage, leakage, and capability-label audit. Choose `pass`,
`minor_fix`, or `escalate`, write `{TRIAGE_REPORT_NAME}`, and write
`{SCIENTIFIC_REPORT_NAME}` only when closing with `pass` or `minor_fix`.
Do not make cosmetic prose edits.
"""


def _series_context_text(source_meta: dict[str, Any]) -> str:
    """生成所属任务序列的上下文核查要求。"""
    variant = source_meta.get("task_variant")
    if not variant:
        return ""
    series_context = (
        f"\nThis task is step {variant['order']} ({variant['stage']}) of a private paper series. "
        f"Verify its question ({variant['question']}) against the claimed evidence ({variant['evidence']}). "
        "The Solver must be able to solve it without any sibling task or its output.\n"
    )
    if variant.get("public_context"):
        series_context += (
            f"The planned public starting context is {variant['public_context']}. "
            "Check that it enables the assigned decision and leaves the assessed choice open.\n"
        )
    if variant.get("method") and variant.get("decision_output"):
        series_context += (
            f"The planned core calculation is {variant['method']}. The planned decision output is "
            f"{variant['decision_output']}. Check that the scored output actually implements both.\n"
        )
    if variant.get("decision_checks"):
        names = ", ".join(variant["decision_checks"])
        series_context += (
            f"Inspect the named decision checks ({names}) against the public question and "
            "their numerical or observable evidence. Preserve their names when repairing the package.\n"
        )
    return series_context


def _task_tree_hashes(task_root: Path) -> dict[str, bytes]:
    """读取 task/ 下全部常规文件的相对路径与原始字节映射，用于防越权修改校验。"""
    return {
        p.relative_to(task_root).as_posix(): p.read_bytes()
        for p in sorted(task_root.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"
    }


def _report_path(task_root: Path) -> Path:
    return task_root.parent / REPORT_NAME


@register_review_type
class ResearchClawBenchReviewType(ReviewType):
    """RCB/HEP 任务的独立审查适配器（支持单阶段深审与三层递进审校）。"""

    name = "researchclawbench"
    supports_progressive_triage = True

    def fingerprint_material(
        self,
        skill_path: Path | None = None,
        *,
        triage_skill_path: Path | None = None,
        triage_enabled: bool = False,
    ) -> Any:
        path = _resolve_skill_path(skill_path)
        material: dict[str, Any] = {
            "policy": REPORT_SCHEMA,
            "reviewer_code": Path(__file__).read_text(encoding="utf-8"),
            "precheck_code": Path(__file__).with_name("hep_review_precheck.py").read_text(encoding="utf-8"),
            "skill": path.read_text(encoding="utf-8"),
            "protocol": Path(__file__).with_name("hep_protocol.md").read_text(encoding="utf-8"),
            "provider": os.environ.get("DEEPSEEK_PROVIDER"),
            "base_url": os.environ.get("DEEPSEEK_BASE_URL"),
        }
        if triage_enabled:
            material["triage_skill"] = _resolve_triage_skill_path(triage_skill_path).read_text(encoding="utf-8")
        return material

    def workspace_name(self, source_workspace: Path, source_meta: dict[str, Any]) -> str:
        return source_meta.get("task_workspace_name") or source_workspace.name

    def _stage_base_workspace(
        self,
        *,
        source_workspace: Path,
        workspace: Path,
        source_meta: dict[str, Any],
    ) -> tuple[Path, str, dict[str, Any]]:
        """拷贝源题包、论文缓存与协议文档，并运行第 0 层确定性快检。"""
        source_task = source_workspace / "task"
        if not source_task.is_dir():
            raise FileNotFoundError(f"RCB source task directory not found: {source_task}")
        workspace.mkdir(parents=True, exist_ok=True)
        task_root = workspace / "task"
        shutil.copytree(source_task, task_root)
        paper_workspace = Path(source_meta["paper_workspace"]) if "paper_workspace" in source_meta else source_workspace
        if (paper_workspace / "_paper_cache").is_dir():
            shutil.copytree(paper_workspace / "_paper_cache", workspace / "_paper_cache")
        protocol_dir = workspace / "_protocol"
        protocol_dir.mkdir()
        shutil.copy2(Path(__file__).with_name("hep_protocol.md"), protocol_dir / "hep_protocol.md")
        precheck = run_review_precheck(
            workspace,
            source_task_root=source_task,
            hidden_leaks=_hidden_key_leaks(task_root),
        )
        target_id = str(source_meta.get("target_id") or source_meta.get("paper_id") or source_workspace.name)
        return task_root, target_id, precheck

    def prepare(
        self,
        *,
        source_workspace: Path,
        workspace: Path,
        source_meta: dict[str, Any],
        skill_path: Path | None = None,
    ) -> PreparedTaskWorkspace:
        task_root, target_id, _precheck = self._stage_base_workspace(
            source_workspace=source_workspace,
            workspace=workspace,
            source_meta=source_meta,
        )
        skill = _resolve_skill_path(skill_path)
        skill_dir = workspace / ".agents" / "skills" / SKILL_NAME
        skill_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(skill, skill_dir / "SKILL.md")
        prompt = (
            f"Read `{PRECHECK_NAME}` and `_protocol/hep_protocol.md` first for Stage 0 deterministic "
            "facts, exact contracts, and the package validation command.\n"
            + build_entry_prompt(target_id)
            + _series_context_text(source_meta)
        )
        return PreparedTaskWorkspace(
            target={
                "target_id": target_id,
                "source_workspace": str(source_workspace),
            },
            workspace=workspace,
            task_root=task_root,
            prompt=prompt,
            skill_dir=skill_dir,
            skill_name=SKILL_NAME,
            meta={
                "phase": "review",
                "source_workspace": str(source_workspace),
                "review_report": str(_report_path(task_root)),
                "enable_root_mcp": True,
            },
        )

    def prepare_triage(
        self,
        *,
        source_workspace: Path,
        workspace: Path,
        source_meta: dict[str, Any],
        triage_skill_path: Path | None = None,
    ) -> PreparedTaskWorkspace:
        """准备工作区、运行第 0 层快检，并部署第 1 层递进初筛技能与入口提示。"""
        task_root, target_id, _precheck = self._stage_base_workspace(
            source_workspace=source_workspace,
            workspace=workspace,
            source_meta=source_meta,
        )
        skill = _resolve_triage_skill_path(triage_skill_path)
        skill_dir = workspace / ".agents" / "skills" / TRIAGE_SKILL_NAME
        skill_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(skill, skill_dir / "SKILL.md")
        prompt = (
            f"Read `{PRECHECK_NAME}` and `_protocol/hep_protocol.md` first.\n"
            + build_triage_entry_prompt(target_id)
            + _series_context_text(source_meta)
        )
        return PreparedTaskWorkspace(
            target={
                "target_id": target_id,
                "source_workspace": str(source_workspace),
            },
            workspace=workspace,
            task_root=task_root,
            prompt=prompt,
            skill_dir=skill_dir,
            skill_name=TRIAGE_SKILL_NAME,
            meta={
                "phase": "review_triage",
                "trace_subdir": "triage",
                "source_workspace": str(source_workspace),
                "review_report": str(_report_path(task_root)),
                "enable_root_mcp": True,
            },
        )

    def prepare_deep_from_triage(
        self,
        *,
        source_workspace: Path,
        workspace: Path,
        source_meta: dict[str, Any],
        skill_path: Path | None = None,
        triage_report: dict[str, Any] | None = None,
        escalation_note: str = "",
    ) -> PreparedTaskWorkspace:
        """在已完成第 1 层初筛的工作区部署第 2 层深审技能，并将分诊问题清单定向注入提示词。"""
        task_root = workspace / "task"
        target_id = str(source_meta.get("target_id") or source_meta.get("paper_id") or source_workspace.name)
        skill = _resolve_skill_path(skill_path)
        skill_dir = workspace / ".agents" / "skills" / SKILL_NAME
        skill_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(skill, skill_dir / "SKILL.md")
        triage_hint = f"\nRead `{PRECHECK_NAME}` and `{TRIAGE_REPORT_NAME}` first.\n"
        if triage_report and triage_report.get("escalation_reasons"):
            reasons = "\n".join(f"- {item}" for item in triage_report["escalation_reasons"])
            triage_hint += f"Stage 1 triage escalated this package for the following concrete reasons:\n{reasons}\n"
        if escalation_note:
            triage_hint += f"System safety guard note: {escalation_note}\n"
        prompt = (
            "Read `_protocol/hep_protocol.md` for exact contracts and the package validation command."
            + triage_hint
            + "\n"
            + build_entry_prompt(target_id)
            + _series_context_text(source_meta)
        )
        return PreparedTaskWorkspace(
            target={
                "target_id": target_id,
                "source_workspace": str(source_workspace),
            },
            workspace=workspace,
            task_root=task_root,
            prompt=prompt,
            skill_dir=skill_dir,
            skill_name=SKILL_NAME,
            meta={
                "phase": "review",
                "source_workspace": str(source_workspace),
                "review_report": str(_report_path(task_root)),
                "enable_root_mcp": True,
            },
        )

    def check_triage_safety(
        self,
        workspace: Path,
        *,
        source_task_root: Path,
        triage_report: dict[str, Any],
    ) -> tuple[bool, str, bool]:
        """对第 1 层初筛结论做代码级安全守卫，返回 (是否可直接闭环, 升级原因, 是否需重置 task/)。"""
        task_root = workspace / "task"
        before = _task_tree_hashes(source_task_root)
        after = _task_tree_hashes(task_root)
        modified = sorted(
            (set(before) ^ set(after))
            | {k for k in set(before) & set(after) if before[k] != after[k]}
        )
        decision = triage_report["decision"]
        confidence = triage_report["confidence"]

        if decision == "escalate":
            return False, "triage_requested_escalation", bool(modified)
        if confidence != "high":
            return False, f"triage_confidence_{confidence}", bool(modified)
        if decision == "pass" and modified:
            return False, f"triage_pass_modified_files:{','.join(modified[:5])}", True

        if decision == "minor_fix":
            # 禁止 minor_fix 改动原始数据文件（CSV/TSV/ROOT）、package_contract.json 或已有 reference.json 数值。
            protected_touched = [
                rel for rel in modified
                if (rel.startswith("data/") and rel.endswith((".csv", ".tsv", ".root")))
                or rel == f"target_study/{PACKAGE_METADATA}"
            ]
            if protected_touched:
                return False, f"triage_minor_fix_protected_files:{','.join(protected_touched)}", True
            ref_rel = "target_study/evaluator/reference.json"
            if ref_rel in modified:
                try:
                    b_ref = json.loads(before[ref_rel].decode("utf-8")).get("values") or {}
                    a_ref = json.loads(after[ref_rel].decode("utf-8")).get("values") or {}
                    if b_ref != a_ref:
                        return False, "triage_minor_fix_changed_reference_values", True
                except (KeyError, UnicodeError, json.JSONDecodeError):
                    return False, "triage_minor_fix_corrupted_reference_json", True

        # 闭环前必须同时通过程序合同、隐藏键泄露与科学报告结构校验。
        require_hep_package = rubric_enabled(source_task_root)
        validation = CONTRACT.validate(task_root, require_hep_package=require_hep_package)
        if not validation.ok:
            first_err = validation.errors[0].code if validation.errors else "unknown"
            return False, f"triage_contract_invalid:{first_err}", bool(modified)
        leaks = _hidden_key_leaks(task_root)
        if leaks:
            return False, f"triage_hidden_key_leak:{leaks[0]}", bool(modified)
        capability_rubric = rubric_enabled(task_root) and rubric_path(task_root).is_file() and (
            json.loads(rubric_path(task_root).read_text(encoding="utf-8")).get("schema_version") in CAPABILITY_SCHEMAS
        )
        try:
            sci = read_scientific_review(workspace, capability_rubric=capability_rubric)
            if sci.get("status") == "failed":
                return False, "triage_scientific_status_failed", bool(modified)
        except (OSError, ValueError, KeyError, json.JSONDecodeError) as exc:
            return False, f"triage_scientific_review_invalid:{exc}", bool(modified)
        return True, "", False

    def validate(self, task_root: Path) -> Any:
        result = CONTRACT.validate(task_root)
        leaks = _hidden_key_leaks(task_root)
        for leak in leaks:
            result.error("hep_answer_key_leak", f"hidden evaluator key leaked into public input: {leak}")
        report_path = _report_path(task_root)
        if not report_path.is_file():
            result.error("hep_review_report_missing", f"missing {REPORT_NAME}")
            return result
        try:
            report = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            result.error("hep_review_report_parse", f"cannot parse {REPORT_NAME}: {exc}")
            return result
        if not isinstance(report, dict):
            result.error("hep_review_report_shape", f"{REPORT_NAME} must contain a JSON object")
            return result
        if report.get("schema_version") != REPORT_SCHEMA:
            result.error("hep_review_report_schema", f"{REPORT_NAME} schema_version is invalid")
        if report.get("status") not in {"accepted", "repaired", "failed"}:
            result.error("hep_review_report_status", f"{REPORT_NAME} status is invalid")
        if not isinstance(report.get("checks"), list) or not report.get("checks"):
            result.error("hep_review_report_checks", f"{REPORT_NAME} checks must be non-empty")
        return result

    def finalize(self, task_root: Path, *, source_task_root: Path | None = None) -> None:
        """合并科学审核与程序校验，新版题包沿用原始论文身份。"""
        require_hep_package = source_task_root is not None and rubric_enabled(source_task_root)
        validation = CONTRACT.validate(task_root, require_hep_package=require_hep_package)
        capability_rubric = rubric_enabled(task_root) and rubric_path(task_root).is_file() and (
            json.loads(rubric_path(task_root).read_text(encoding="utf-8")).get("schema_version") in CAPABILITY_SCHEMAS
        )
        scientific = read_scientific_review(task_root.parent, capability_rubric=capability_rubric)
        if require_hep_package and rubric_enabled(task_root):
            relative = Path("target_study") / PACKAGE_METADATA
            if (task_root / relative).read_bytes() != (source_task_root / relative).read_bytes():
                validation.error("hep_package_contract_changed", "review changed the target paper metadata")
        checks = [
            {
                "code": issue.code,
                "level": issue.level,
                "message": issue.message,
            }
            for issue in validation.issues
        ]
        leaks = _hidden_key_leaks(task_root)
        for leak in leaks:
            validation.error("hep_answer_key_leak", f"hidden evaluator key leaked into public input: {leak}")
            checks.append({
                "code": "hep_answer_key_leak",
                "level": "error",
                "message": f"hidden evaluator key leaked into public input: {leak}",
            })
        if validation.ok:
            checks.append({
                "code": "package_contract",
                "level": "pass",
                "message": "RCB and HEP contracts passed",
            })
        checks.extend({
            "code": f"science:{check['name']}",
            "level": {"pass": "pass", "concern": "warning", "fail": "error"}[check["assessment"]],
            "message": check["evidence"],
        } for check in scientific["checks"])
        report = {
            "schema_version": REPORT_SCHEMA,
            "status": scientific["status"] if validation.ok else "failed",
            "checks": checks,
            "scientific_review": scientific,
        }
        precheck_path = task_root.parent / PRECHECK_NAME
        if precheck_path.is_file():
            precheck = json.loads(precheck_path.read_text(encoding="utf-8"))
            report["precheck"] = {
                "contract_ok": precheck.get("contract_ok"),
                "hard_issue_count": precheck.get("hard_issue_count"),
                "advisory_flag_count": precheck.get("advisory_flag_count"),
                "recommend_escalate": precheck.get("recommend_escalate"),
            }
        triage_path = task_root.parent / TRIAGE_REPORT_NAME
        if triage_path.is_file():
            report["triage"] = json.loads(triage_path.read_text(encoding="utf-8"))
        atomic_write_json(_report_path(task_root), report)

    def report_status(self, task_root: Path) -> str:
        try:
            report = json.loads(_report_path(task_root).read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return ""
        return str(report.get("status") or "") if isinstance(report, dict) else ""

    def export_public(self, task_root: Path, public_root: Path) -> list[Path]:
        return CONTRACT.export_public(task_root, public_root)
