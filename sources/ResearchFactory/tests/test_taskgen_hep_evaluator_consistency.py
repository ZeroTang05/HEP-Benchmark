"""HEP 确定性一致性校验、去重占位校验、v4 原子小项解耦计分与轨迹级核心门控验收测试。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from researchfactory.taskgen.tasks.researchclawbench.hep_batch_report import collect_batch_report
from researchfactory.taskgen.tasks.researchclawbench.hep_evaluator import (
    CONTRACT as EVALUATOR,
    HEP_EVALUATOR_SCHEMA,
    HEP_REFERENCE_SCHEMA,
)
from researchfactory.taskgen.tasks.researchclawbench.hep_judge import (
    HEP_JUDGEMENT_SCHEMA,
    audit_judgement,
    build_judge_prompt,
    stage_judge_workspace,
    validate_judgement,
)
from researchfactory.taskgen.tasks.researchclawbench.hep_rubric import (
    ATOMIC_GATE_SCHEMA,
    MAX_ATOMIC_JUDGE_WORDS,
    validate_rubric_bundle,
)


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def _make_task(root: Path, schema: dict[str, object], reference: dict[str, object], checklist: dict[str, object]) -> Path:
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "related_work").mkdir(parents=True, exist_ok=True)
    _write_json(root / "task_info.json", {"task": "Fit E0.", "data": []})
    _write_json(root / "target_study/package_contract.json", {"schema_version": "researchfactory.hep_package.v1"})
    _write_json(root / "target_study/evaluator/schema.json", schema)
    _write_json(root / "target_study/evaluator/reference.json", reference)
    _write_json(root / "target_study/checklist.json", checklist)
    return root


def test_evaluator_consistency_and_v4_atomic_gate_validation(tmp_path: Path) -> None:
    schema = {
        "schema_version": HEP_EVALUATOR_SCHEMA,
        "required_outputs": [
            {"path": "results.json", "format": "json", "description": "fit outputs"},
            {"path": "report.md", "format": "text", "description": "report"},
        ],
        "numeric_checks": [
            {"name": "e0", "output": "results.json", "json_pointer": "/E0", "reference": "ref_e0", "abs_tolerance": 1.0},
        ],
        "consistency_checks": [
            {"name": "chi2_nonneg", "output": "results.json", "op": "non_negative", "lhs": "/chi2_two"},
            {"name": "delta_match", "output": "results.json", "op": "diff", "lhs": "/delta_chi2", "a": "/chi2_single", "b": "/chi2_two", "abs_tolerance": 1e-3},
        ],
        "distinct_value_checks": [
            {"name": "exp_ranges", "output": "results.json", "json_pointers": ["/exp/a", "/exp/b", "/exp/c"], "min_distinct": 2},
        ],
    }
    reference = {"schema_version": HEP_REFERENCE_SCHEMA, "values": {"ref_e0": 42.0}}
    checklist = {
        "schema_version": ATOMIC_GATE_SCHEMA,
        "groups": [
            {
                "id": "g1",
                "title": "Main",
                "weight": 1.0,
                "items": [
                    {"id": "e0_item", "criterion": "E0", "weight": 0.5, "check": "numeric:e0", "capability": "data_analysis"},
                    {"id": "delta_item", "criterion": "delta", "weight": 0.25, "check": "consistency:delta_match", "capability": "physical_consistency"},
                    {"id": "distinct_item", "criterion": "distinct", "weight": 0.25, "check": "distinct:exp_ranges", "capability": "knowledge_understanding"},
                ],
            }
        ],
        "critical_gates": [
            {
                "id": "gate_core_method",
                "category": "method",
                "output": "report.md",
                "criterion": "In the final converged fitting code, optimize both nested models over the declared bins rather than holding nuisance parameters fixed.",
            }
        ],
    }
    task_root = _make_task(tmp_path / "task", schema, reference, checklist)

    good_solver = tmp_path / "solver_good"
    _write_json(good_solver / "results.json", {
        "E0": 42.1, "chi2_two": 18.0, "chi2_single": 72.0, "delta_chi2": 54.0,
        "exp": {"a": "1-100 GeV", "b": "20-200 GeV", "c": "1-300 GeV"},
    })
    (good_solver / "report.md").write_text("Nested fit report.\n", encoding="utf-8")
    res_good = EVALUATOR.evaluate(task_root, good_solver)
    assert res_good.passed is True
    assert res_good.score == pytest.approx(1.0)
    assert res_good.critical_gates is not None and len(res_good.critical_gates) == 1

    # 验证 v4 禁止在计分小项上放置 critical，且禁止超过 MAX_ATOMIC_JUDGE_WORDS 的大打包项
    bad_crit = json.loads(json.dumps(checklist))
    bad_crit["groups"][0]["items"][0]["critical"] = True
    with pytest.raises(ValueError, match="must not carry 'critical'"):
        validate_rubric_bundle(bad_crit, schema)

    bad_bundle = json.loads(json.dumps(checklist))
    bad_bundle["groups"][0]["items"][0]["weight"] = 0.4
    bad_bundle["groups"][0]["items"].append({
        "id": "overlong_judge",
        "criterion": " ".join(["word"] * (MAX_ATOMIC_JUDGE_WORDS + 5)),
        "weight": 0.1,
        "check": "judge",
        "output": "report.md",
        "capability": "physical_consistency",
    })
    with pytest.raises(ValueError, match="decouple into separate atomic items"):
        validate_rubric_bundle(bad_bundle, schema)


def test_decoupled_critical_gate_preserves_additive_score_and_flags_manual_review(tmp_path: Path) -> None:
    """核心门控失败时不砍上限、不改总分，仅独立输出 needs_manual_review 指标并强制关联轨迹事件。"""
    task_root = _make_task(
        tmp_path / "task",
        schema={"schema_version": HEP_EVALUATOR_SCHEMA, "required_outputs": [{"path": "report.md", "format": "text"}]},
        reference={"schema_version": HEP_REFERENCE_SCHEMA, "values": {}},
        checklist={
            "schema_version": ATOMIC_GATE_SCHEMA,
            "groups": [{
                "id": "g1", "title": "Fit and conclusion", "weight": 1.0,
                "items": [
                    {"id": "val", "criterion": "val", "weight": 0.9, "check": "numeric:val", "capability": "data_analysis"},
                    {"id": "sign_item", "criterion": "State the positive chi-squared improvement.", "weight": 0.1, "check": "judge", "output": "report.md", "capability": "physical_consistency"},
                ],
            }],
            "critical_gates": [{
                "id": "gate_final_theory",
                "category": "theory",
                "output": "report.md",
                "criterion": "In the final converged model producing the submitted numbers, use a physically valid parent-daughter spallation relation (ignore self-corrected earlier tries).",
            }],
        },
    )
    deterministic = {
        "passed": True,
        "score": 1.0,
        "checks": [
            {"name": "required_output:report.md", "passed": True, "readable": True, "message": "ok"},
            {"name": "numeric:val", "passed": True, "message": "ok"},
        ],
        "rubric": [
            {
                "id": "g1",
                "title": "Fit and conclusion",
                "weight": 1.0,
                "items": [
                    {"id": "val", "criterion": "val", "weight": 0.9, "check": "numeric:val", "capability": "data_analysis"},
                    {"id": "sign_item", "criterion": "State the positive chi-squared improvement.", "weight": 0.1, "check": "judge", "output": "report.md", "capability": "physical_consistency"},
                ],
            }
        ],
        "critical_gates": [
            {
                "id": "gate_final_theory",
                "category": "theory",
                "output": "report.md",
                "criterion": "In the final converged model producing the submitted numbers, use a physically valid parent-daughter spallation relation (ignore self-corrected earlier tries).",
            }
        ],
    }
    eval_path = tmp_path / "evaluation.json"
    _write_json(eval_path, deterministic)
    solver_dir = tmp_path / "solver_out"
    solver_dir.mkdir()
    (solver_dir / "report.md").write_text("Delta chi2 = +12.4.\n", encoding="utf-8")

    solver_trace = [
        {"event": 1, "type": "tool_call", "tool": "bash", "call_id": "1", "input": "{}"},
        {"event": 2, "type": "tool_result", "call_id": "1", "status": "completed", "result": "ok"},
        {"event": 3, "type": "final", "text": "Submitted final report with wrong spallation parent Z."},
    ]
    staged = stage_judge_workspace(
        task_root=task_root,
        solver_root=solver_dir,
        evaluation_path=eval_path,
        workspace=tmp_path / "judge_ws",
        solver_trace=solver_trace,
    )
    assert staged.trace_path is not None and staged.trace_path.is_file()
    prompt = build_judge_prompt(task_id="hep-v4-test", input_data=staged)
    assert "allow self-correction" in prompt
    assert "completely decoupled from `rubric_score`" in prompt
    assert "critical_gate_results" in prompt

    judge_path = tmp_path / "judge_result.json"
    _write_json(judge_path, {
        "schema_version": HEP_JUDGEMENT_SCHEMA,
        "deterministic_score": 1.0,
        "deterministic_passed": True,
        "scientific_assessment": "needs_review",
        "dimensions": [
            {"name": "method", "assessment": "fail", "reason": "Final spallation parent violates Z_parent > Z_daughter."},
            {"name": "uncertainty", "assessment": "pass", "reason": "ok"},
            {"name": "interpretation", "assessment": "pass", "reason": "ok"},
        ],
        "rubric_results": [
            {"id": "sign_item", "passed": True, "reason": "Correctly states Delta chi2 = +12.4."},
        ],
        "critical_gate_results": [
            {
                "id": "gate_final_theory",
                "passed": False,
                "reason": "Final report and event 3 retain Si (Z=14) as fragmentation parent of P (Z=15) without correction.",
                "event_refs": [3],
            }
        ],
        "reason": "High item completion score, but final nuclear spallation theory has a fundamental defect.",
        "rubric_score": 1.0,
    })
    raw_events = tmp_path / "events.jsonl"
    raw_events.write_text(
        json.dumps({"type": "tool_call", "callId": "1", "tool": "bash", "input": {}}) + "\n"
        + json.dumps({"type": "tool_result", "callId": "1", "status": "completed", "result": "ok"}) + "\n",
        encoding="utf-8",
    )

    validated = validate_judgement(
        judge_path,
        deterministic,
        solver_trace=solver_trace,
        solver_events_path=raw_events,
    )

    # 核心断言：总分保持真实原子累加值 1.0（绝不被 0.5 封顶），同时触发 needs_manual_review 指标
    assert validated["rubric_score"] == pytest.approx(1.0)
    assert "raw_rubric_score" not in validated
    assert validated["critical_gate_failed"] == ["gate_final_theory"]
    assert validated["needs_manual_review"] is True
    assert any("critical_gate_failed" in r for r in validated["manual_review_reasons"])
    assert validated["consistency_audit"]["needs_secondary_review"] is False
    assert validated["tool_call_metrics"]["total_calls"] == 1

    # 验证 contradictory_pass_verdict 检测同时覆盖 rubric_results 与 critical_gate_results
    contradictory = {
        "scientific_assessment": "accepted",
        "rubric_score": 1.0,
        "dimensions": [{"name": "method", "assessment": "pass", "reason": "ok"}],
        "critical_gate_results": [
            {"id": "gate_final_theory", "passed": True, "reason": "Written form is inconsistent by a factor of 2 with the second formula."},
        ],
    }
    audit = audit_judgement(contradictory)
    assert audit["needs_secondary_review"] is True
    assert audit["flags"][0]["code"] == "contradictory_pass_verdict"

    # 验证 batch report 汇总 needs_manual_review 与 critical_gate_failed
    batch = tmp_path / "batch"
    _write_json(batch / "doi_one/_meta.json", {"target_id": "doi:one", "status": "ok", "validation_ok": True})
    review = tmp_path / "review"
    _write_json(review / "doi_one/hep_review_report.json", {"status": "accepted"})
    score = tmp_path / "score"
    _write_json(score / "evaluation.json", {"score": 1.0, "passed": True})
    judge_dir = tmp_path / "judge"
    _write_json(judge_dir / "judge_result.json", validated)

    summary = collect_batch_report(batch, review_root=review, score_root=score, judge_root=judge_dir)
    assert summary["entries"][0]["rubric_score"] == pytest.approx(1.0)
    assert summary["entries"][0]["needs_manual_review"] is True
    assert summary["entries"][0]["critical_gate_failed"] == ["gate_final_theory"]
    assert summary["entries"][0]["fully_accepted"] is False
