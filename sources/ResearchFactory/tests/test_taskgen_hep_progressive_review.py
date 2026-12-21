"""测试三层递进式 HEP Reviewer：L0 确定性快检、多阶段模型切换与安全守卫路由。"""
from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest

from researchfactory.core.config import load_config
from researchfactory.taskgen.agents.deepseek_harness import build_request
from researchfactory.taskgen.core.runner import run_review_batch
from researchfactory.taskgen.core.types import AgentAdapter, AgentResult, TaskGenJob
from researchfactory.taskgen.tasks.researchclawbench.hep_review_precheck import (
    PRECHECK_NAME,
    PRECHECK_SCHEMA,
    run_review_precheck,
)
from researchfactory.taskgen.tasks.researchclawbench.reviewer import (
    SCIENTIFIC_CHECKS,
    SCIENTIFIC_REPORT_NAME,
    SCIENTIFIC_SCHEMA,
    TRIAGE_REPORT_NAME,
    TRIAGE_SCHEMA,
    read_review_triage,
)
from researchfactory.utils.storage import atomic_write_json

REAL_RUN_ROOT = Path(__file__).resolve().parents[3] / "runs/20261204-132000-ams02-gpt62-taskgen"
SAMPLE_PAPER = REAL_RUN_ROOT / "doi_10.1016_j.physrep.2020.09.003--10d8c32efa5f"
SAMPLE_TASK_NAME = "positron-source-cutoff-profile"


def _write_passing_scientific_review(workspace: Path, *, status: str = "accepted", v3: bool = True) -> None:
    """写入结构合法的 scientific_review.json。"""
    names = SCIENTIFIC_CHECKS + (("capability_evidence",) if v3 else ())
    payload = {
        "schema_version": SCIENTIFIC_SCHEMA,
        "status": status,
        "checks": [
            {"name": name, "assessment": "pass", "evidence": f"verified {name} from staged files"}
            for name in names
        ],
        "summary": "verified package",
    }
    atomic_write_json(workspace / SCIENTIFIC_REPORT_NAME, payload)


class _ScriptedTwoStageAgent(AgentAdapter):
    """按脚本模拟不同阶段的模型响应，用于验证 runner 的真实状态机与安全守卫。"""

    name = "scripted_two_stage"
    uses_skill = True

    def __init__(self, triage_handler, deep_handler=None) -> None:
        self.triage_handler = triage_handler
        self.deep_handler = deep_handler
        self.calls: list[dict[str, Any]] = []

    def generate(self, job: TaskGenJob) -> AgentResult:
        phase = str(job.extra.get("phase") or "")
        self.calls.append({
            "phase": phase,
            "model": job.model,
            "reasoning_effort": job.reasoning_effort,
            "skill_name": job.skill_name,
            "trace_subdir": job.extra.get("trace_subdir"),
            "base_url": job.extra.get("base_url"),
            "prompt": job.prompt,
        })
        if phase == "review_triage":
            return self.triage_handler(job)
        if self.deep_handler is None:
            raise AssertionError("不该触发深审阶段")
        return self.deep_handler(job)


def _stage_minimal_build_root(tmp_path: Path) -> Path:
    """从真实产出的任务包拷贝 1 道题，构造独立可控的 build 输入目录。"""
    if not (SAMPLE_PAPER / "tasks" / SAMPLE_TASK_NAME / "task").is_dir():
        pytest.skip("本地未找到真实样例任务包")
    build_root = tmp_path / "build"
    paper_out = build_root / SAMPLE_PAPER.name
    shutil.copytree(SAMPLE_PAPER / "tasks" / SAMPLE_TASK_NAME, paper_out / "tasks" / SAMPLE_TASK_NAME)
    if (SAMPLE_PAPER / "_paper_cache").is_dir():
        shutil.copytree(SAMPLE_PAPER / "_paper_cache", paper_out / "_paper_cache")
    src_meta = json.loads((SAMPLE_PAPER / "_meta.json").read_text(encoding="utf-8"))
    selected_variants = [v for v in src_meta.get("tasks", []) if v.get("id") == SAMPLE_TASK_NAME]
    meta = {
        **src_meta,
        "workspace": str(paper_out),
        "tasks": selected_variants,
    }
    atomic_write_json(paper_out / "_meta.json", meta)
    return build_root


def test_build_request_stage_model_overrides_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """确认显式传入的阶段模型优先于 DEEPSEEK_MODEL 环境变量，且 trace_subdir 生效。"""
    monkeypatch.setenv("DEEPSEEK_MODEL", "global-default-model")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://global.example/v1")
    skill_dir = tmp_path / "skill"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text("skill body", encoding="utf-8")
    job = TaskGenJob(
        target={"target_id": "doi:test"},
        workspace=tmp_path / "ws",
        prompt="hello",
        model="stage-small-model",
        reasoning_effort="medium",
        skill_dir=skill_dir,
        skill_name="triage",
        extra={
            "model": "stage-small-model",
            "trace_subdir": "triage",
            "base_url": "https://triage.example/v1",
            "api_key_env": "CUSTOM_TRIAGE_KEY",
        },
    )
    req = build_request(job)
    assert req["model"] == "stage-small-model"
    assert req["reasoning_effort"] == "medium"
    assert req["base_url"] == "https://triage.example/v1"
    assert req["api_key_env"] == "CUSTOM_TRIAGE_KEY"
    assert req["trace_dir"].endswith("/agent_trace/triage")


def test_config_loads_progressive_review_overrides() -> None:
    """确认配置文件无硬编码模型名，且支持通过 overrides 动态配置各阶段模型。"""
    default_cfg = load_config()
    assert default_cfg.taskgen.review.triage_model == ""
    custom = load_config([
        "taskgen.review.triage_model=any-fast-model",
        "taskgen.review.triage_reasoning_effort=medium",
        "taskgen.review.triage_timeout=300",
        "taskgen.review.model=any-deep-model",
    ])
    assert custom.taskgen.review.triage_model == "any-fast-model"
    assert custom.taskgen.review.triage_reasoning_effort == "medium"
    assert custom.taskgen.review.triage_timeout == 300
    assert custom.taskgen.review.model == "any-deep-model"


def test_layer0_precheck_detects_missing_required_keys_on_real_package(tmp_path: Path) -> None:
    """在真实任务包 positron-source-cutoff-profile 上验证第 0 层快检能 0 Token 检出缺失的 required_keys。"""
    src_task = SAMPLE_PAPER / "tasks" / SAMPLE_TASK_NAME / "task"
    if not src_task.is_dir():
        pytest.skip("本地未找到真实样例任务包")
    ws = tmp_path / "ws"
    shutil.copytree(src_task, ws / "task")
    # 模拟未补齐 required_keys 的 JSON 输出契约，验证 L0 快检准确捕获该硬性问题。
    schema_path = ws / "task/target_study/evaluator/schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    for out in schema.get("required_outputs", []):
        if out.get("format") == "json":
            out.pop("required_keys", None)
    atomic_write_json(schema_path, schema)
    report = run_review_precheck(ws, source_task_root=ws / "task")
    assert report["schema_version"] == PRECHECK_SCHEMA
    assert (ws / PRECHECK_NAME).is_file()
    codes = {item["code"] for item in report["hard_issues"]}
    assert "json_output_missing_required_keys" in codes
    assert report["verified_facts"]["data"]["csv_files"] >= 1
    assert report["verified_facts"]["data"]["csv_hash_verified"] == report["verified_facts"]["data"]["csv_files"]


def test_progressive_review_pass_skips_deep_stage(tmp_path: Path) -> None:
    """初筛高置信 pass 且未修改文件、报告校验通过时，直接闭环且不调用深审模型。"""
    build_root = _stage_minimal_build_root(tmp_path)
    out_root = tmp_path / "reviewed"

    def triage_pass(job: TaskGenJob) -> AgentResult:
        assert (job.workspace / PRECHECK_NAME).is_file()
        atomic_write_json(job.workspace / TRIAGE_REPORT_NAME, {
            "schema_version": TRIAGE_SCHEMA,
            "decision": "pass",
            "confidence": "high",
            "issues": [],
            "repairs_applied": [],
            "escalation_reasons": [],
            "summary": "Clean package",
        })
        _write_passing_scientific_review(job.workspace, status="accepted")
        return AgentResult(status="ok", returncode=0, message="triage pass", duration_s=1.2)

    agent = _ScriptedTwoStageAgent(triage_pass)
    outcomes = run_review_batch(
        input_root=build_root,
        output_root=out_root,
        task_type_name="researchclawbench",
        agent_name="deepseek_harness",
        model="deep-model-x",
        reasoning_effort="high",
        jobs=1,
        max_turns=40,
        timeout=600,
        agent_adapter=agent,
        triage_model="fast-model-y",
        triage_reasoning_effort="medium",
        triage_runtime_extra={"base_url": "https://fast.example/v1"},
    )
    assert len(outcomes) == 1
    assert outcomes[0].status == "ok"
    assert outcomes[0].triage_decision == "pass"
    assert outcomes[0].escalated is False
    assert outcomes[0].triage_model == "fast-model-y"
    assert len(agent.calls) == 1
    assert agent.calls[0]["model"] == "fast-model-y"
    assert agent.calls[0]["reasoning_effort"] == "medium"
    assert agent.calls[0]["base_url"] == "https://fast.example/v1"


def test_progressive_review_safety_guard_resets_and_escalates_on_illegal_pass_edit(tmp_path: Path) -> None:
    """若初筛报 pass 却改动了 task/ 文件，安全守卫必须重置 task/ 并自动升级给深审模型。"""
    build_root = _stage_minimal_build_root(tmp_path)
    out_root = tmp_path / "reviewed"
    orig_text = (build_root / SAMPLE_PAPER.name / "tasks" / SAMPLE_TASK_NAME / "task/task_info.json").read_text(encoding="utf-8")

    def bad_triage(job: TaskGenJob) -> AgentResult:
        # 违规：报 pass 却改写 task_info.json
        (job.workspace / "task/task_info.json").write_text('{"tampered": true}\n', encoding="utf-8")
        atomic_write_json(job.workspace / TRIAGE_REPORT_NAME, {
            "schema_version": TRIAGE_SCHEMA,
            "decision": "pass",
            "confidence": "high",
            "issues": [],
            "repairs_applied": [],
            "escalation_reasons": [],
            "summary": "Claimed pass after editing",
        })
        _write_passing_scientific_review(job.workspace, status="accepted")
        return AgentResult(status="ok", returncode=0, message="tampered", duration_s=0.5)

    def deep_review(job: TaskGenJob) -> AgentResult:
        # 确认安全守卫已将 task_info.json 还原为原始版本再交给深审模型。
        assert (job.workspace / "task/task_info.json").read_text(encoding="utf-8") == orig_text
        assert "triage_pass_modified_files" in job.prompt
        triage = read_review_triage(job.workspace)
        assert "triage_pass_modified_files" in triage.get("auto_escalated_reason", "")
        _write_passing_scientific_review(job.workspace, status="repaired")
        return AgentResult(status="ok", returncode=0, message="deep ok", duration_s=2.5)

    agent = _ScriptedTwoStageAgent(bad_triage, deep_review)
    outcomes = run_review_batch(
        input_root=build_root,
        output_root=out_root,
        task_type_name="researchclawbench",
        agent_name="deepseek_harness",
        model="deep-model-z",
        reasoning_effort="high",
        jobs=1,
        max_turns=40,
        timeout=600,
        agent_adapter=agent,
        triage_model="fast-model-a",
        triage_reasoning_effort="low",
    )
    assert outcomes[0].status == "ok"
    assert outcomes[0].escalated is True
    assert len(agent.calls) == 2
    assert agent.calls[0]["model"] == "fast-model-a"
    assert agent.calls[1]["model"] == "deep-model-z"
    assert agent.calls[1]["reasoning_effort"] == "high"


def test_progressive_review_safety_guard_blocks_reference_value_edit_in_minor_fix(tmp_path: Path) -> None:
    """若初筛 minor_fix 擅自篡改 reference.json 数值，安全守卫必须重置并升级深审。"""
    build_root = _stage_minimal_build_root(tmp_path)
    out_root = tmp_path / "reviewed"

    def illegal_minor_fix(job: TaskGenJob) -> AgentResult:
        ref_path = job.workspace / "task/target_study/evaluator/reference.json"
        ref = json.loads(ref_path.read_text(encoding="utf-8"))
        first_key = next(iter(ref["values"]))
        ref["values"][first_key] = 999999.0
        atomic_write_json(ref_path, ref)
        atomic_write_json(job.workspace / TRIAGE_REPORT_NAME, {
            "schema_version": TRIAGE_SCHEMA,
            "decision": "minor_fix",
            "confidence": "high",
            "issues": [],
            "repairs_applied": ["edited ref"],
            "escalation_reasons": [],
            "summary": "edited ref",
        })
        _write_passing_scientific_review(job.workspace, status="repaired")
        return AgentResult(status="ok", returncode=0, message="edited ref", duration_s=0.5)

    def deep_review(job: TaskGenJob) -> AgentResult:
        ref = json.loads((job.workspace / "task/target_study/evaluator/reference.json").read_text(encoding="utf-8"))
        assert all(v != 999999.0 for v in ref["values"].values())
        _write_passing_scientific_review(job.workspace, status="repaired")
        return AgentResult(status="ok", returncode=0, message="deep ok", duration_s=1.0)

    agent = _ScriptedTwoStageAgent(illegal_minor_fix, deep_review)
    outcomes = run_review_batch(
        input_root=build_root,
        output_root=out_root,
        task_type_name="researchclawbench",
        agent_name="deepseek_harness",
        model="deep-model-2",
        reasoning_effort="high",
        jobs=1,
        max_turns=40,
        timeout=600,
        agent_adapter=agent,
        triage_model="fast-model-1",
    )
    assert outcomes[0].status == "ok"
    assert outcomes[0].escalated is True
    assert len(agent.calls) == 2
