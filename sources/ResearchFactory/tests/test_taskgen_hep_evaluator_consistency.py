"""HEP 确定性一致性校验、去重占位校验与关键项门控验收测试。"""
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
    CRITICAL_FAILURE_SCORE_CAP,
    HEP_JUDGEMENT_SCHEMA,
    audit_judgement,
    validate_judgement,
)


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def _make_task(root: Path, schema: dict[str, object], reference: dict[str, object], checklist: dict[str, object]) -> Path:
    _write_json(root / "target_study/package_contract.json", {"schema_version": "researchfactory.hep_package.v1"})
    _write_json(root / "target_study/evaluator/schema.json", schema)
    _write_json(root / "target_study/evaluator/reference.json", reference)
    _write_json(root / "target_study/checklist.json", checklist)
    return root


def test_evaluator_consistency_and_distinct_value_checks(tmp_path: Path) -> None:
    schema = {
        "schema_version": HEP_EVALUATOR_SCHEMA,
        "required_outputs": [
            {"path": "results.json", "format": "json", "description": "fit outputs"},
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
        "schema_version": "researchfactory.hep_checklist.v3",
        "groups": [
            {
                "id": "g1",
                "title": "Main",
                "weight": 1.0,
                "items": [
                    {"id": "e0_item", "criterion": "E0", "weight": 0.5, "check": "numeric:e0", "capability": "data_analysis", "critical": True},
                    {"id": "delta_item", "criterion": "delta", "weight": 0.25, "check": "consistency:delta_match", "capability": "physical_consistency"},
                    {"id": "distinct_item", "criterion": "distinct", "weight": 0.25, "check": "distinct:exp_ranges", "capability": "knowledge_understanding"},
                ],
            }
        ],
    }
    task_root = _make_task(tmp_path / "task", schema, reference, checklist)

    good_solver = tmp_path / "solver_good"
    _write_json(good_solver / "results.json", {
        "E0": 42.1, "chi2_two": 18.0, "chi2_single": 72.0, "delta_chi2": 54.0,
        "exp": {"a": "1-100 GeV", "b": "20-200 GeV", "c": "1-300 GeV"},
    })
    res_good = EVALUATOR.evaluate(task_root, good_solver)
    assert res_good.passed is True
    assert res_good.score == pytest.approx(1.0)

    bad_solver = tmp_path / "solver_bad"
    _write_json(bad_solver / "results.json", {
        "E0": 42.1, "chi2_two": 18.0, "chi2_single": 72.0, "delta_chi2": 10.0,
        "exp": {"a": "100-300 GeV", "b": "100-300 GeV", "c": "100-300 GeV"},
    })
    res_bad = EVALUATOR.evaluate(task_root, bad_solver)
    checks_by_name = {c.name: c.passed for c in res_bad.checks}
    assert checks_by_name["consistency:delta_match"] is False
    assert checks_by_name["distinct:exp_ranges"] is False
    assert res_bad.score == pytest.approx(0.5)


def test_critical_failure_caps_score_and_flags_audit_and_batch(tmp_path: Path) -> None:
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
                    {"id": "conclusion", "criterion": "correct sign", "weight": 0.1, "check": "judge", "output": "report.md", "capability": "physical_consistency", "critical": True},
                ],
            }
        ],
    }
    judge_path = tmp_path / "judge_result.json"
    _write_json(judge_path, {
        "schema_version": HEP_JUDGEMENT_SCHEMA,
        "deterministic_score": 1.0,
        "deterministic_passed": True,
        "scientific_assessment": "needs_review",
        "dimensions": [
            {"name": "method", "assessment": "pass", "reason": "ok"},
            {"name": "uncertainty", "assessment": "pass", "reason": "ok"},
            {"name": "interpretation", "assessment": "fail", "reason": "Conclusion has opposite polarity."},
        ],
        "rubric_results": [
            {"id": "conclusion", "passed": False, "reason": "Report states opposite polarity of the statistical test."},
        ],
        "reason": "Conclusion reversed.",
        "rubric_score": 0.9,
    })
    trace = tmp_path / "events.jsonl"
    trace.write_text(
        json.dumps({"type": "tool_call", "callId": "1", "tool": "bash", "input": {}}) + "\n"
        + json.dumps({"type": "tool_result", "callId": "1", "status": "completed", "result": "ok"}) + "\n",
        encoding="utf-8",
    )

    validated = validate_judgement(judge_path, deterministic, solver_events_path=trace)

    assert validated["raw_rubric_score"] == pytest.approx(0.9)
    assert validated["critical_failed"] == ["conclusion"]
    assert validated["rubric_score"] == pytest.approx(CRITICAL_FAILURE_SCORE_CAP)
    assert validated["consistency_audit"]["needs_secondary_review"] is True
    assert any(f["code"] == "critical_item_failed" for f in validated["consistency_audit"]["flags"])
    assert validated["tool_call_metrics"]["total_calls"] == 1
    assert validated["tool_call_metrics"]["success_rate"] == pytest.approx(1.0)

    # 验证 contradictory_pass_verdict 检测
    contradictory = {
        "scientific_assessment": "accepted",
        "rubric_score": 1.0,
        "dimensions": [{"name": "method", "assessment": "pass", "reason": "ok"}],
        "rubric_results": [
            {"id": "model_form", "passed": True, "reason": "Written form is inconsistent by a factor of 2 with the second formula."},
        ],
    }
    audit = audit_judgement(contradictory)
    assert audit["needs_secondary_review"] is True
    assert audit["flags"][0]["code"] == "contradictory_pass_verdict"

    # 验证 batch report 的 fully_accepted 和 tool_call_summary
    batch = tmp_path / "batch"
    _write_json(batch / "doi_one/_meta.json", {"target_id": "doi:one", "status": "ok", "validation_ok": True})
    review = tmp_path / "review"
    _write_json(review / "doi_one/hep_review_report.json", {"status": "accepted"})
    score = tmp_path / "score"
    _write_json(score / "evaluation.json", {"score": 1.0, "passed": True})
    judge_dir = tmp_path / "judge"
    _write_json(judge_dir / "judge_result.json", validated)

    summary = collect_batch_report(batch, review_root=review, score_root=score, judge_root=judge_dir)
    assert summary["entries"][0]["fully_accepted"] is False
    assert summary["tool_call_summary"]["total_calls"] == 1
    assert summary["tool_call_summary"]["micro_success_rate"] == pytest.approx(1.0)
