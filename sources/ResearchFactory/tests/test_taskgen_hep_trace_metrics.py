"""HEP 轨迹工具调用统计模块验收测试。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from researchfactory.taskgen.tasks.researchclawbench.hep_trace_metrics import (
    TOOL_CALL_METRICS_SCHEMA,
    aggregate_tool_call_metrics,
    compute_tool_call_metrics,
)


def _write_jsonl(path: Path, rows: list[dict[str, object]]) -> Path:
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
    return path


def test_compute_tool_call_metrics_distinguishes_bash_nonzero_and_harness_errors(tmp_path: Path) -> None:
    trace = _write_jsonl(tmp_path / "events.jsonl", [
        {"type": "tool_call", "callId": "c1", "tool": "read", "input": {"file_path": "a.csv"}},
        {"type": "tool_result", "callId": "c1", "status": "completed", "result": "ok"},
        {"type": "tool_call", "callId": "c2", "tool": "bash", "input": {"command": "python ok.py"}},
        {"type": "tool_result", "callId": "c2", "status": "completed", "result": "done\n[exit code: 0]"},
        {"type": "tool_call", "callId": "c3", "tool": "bash", "input": {"command": "python bad.py"}},
        {"type": "tool_result", "callId": "c3", "status": "completed", "result": "Traceback...\n[exit code: 1]"},
        {"type": "tool_call", "callId": "c4", "tool": "edit", "input": {"file_path": "a.py"}},
        {"type": "tool_result", "callId": "c4", "status": "error", "result": "Error: old_string == new_string"},
        {"type": "tool_call", "callId": "c5", "tool": "write", "input": {"file_path": "b.py"}},
    ])

    metrics = compute_tool_call_metrics(trace)

    assert metrics["schema_version"] == TOOL_CALL_METRICS_SCHEMA
    assert metrics["total_calls"] == 5
    assert metrics["succeeded_calls"] == 2
    assert metrics["failed_calls"] == 2
    assert metrics["unresolved_calls"] == 1
    assert metrics["success_rate"] == pytest.approx(2 / 5)
    assert metrics["failure_breakdown"] == {"harness_error": 1, "non_zero_exit": 1}
    assert metrics["by_tool"]["bash"]["succeeded"] == 1
    assert metrics["by_tool"]["bash"]["failed"] == 1
    assert metrics["by_tool"]["bash"]["failure_breakdown"] == {"harness_error": 0, "non_zero_exit": 1}
    assert metrics["by_tool"]["edit"]["failure_breakdown"] == {"harness_error": 1, "non_zero_exit": 0}
    assert metrics["by_tool"]["write"]["unresolved"] == 1


def test_compute_tool_call_metrics_handles_empty_trace(tmp_path: Path) -> None:
    trace = _write_jsonl(tmp_path / "empty.jsonl", [{"type": "text", "text": "hello"}])
    metrics = compute_tool_call_metrics(trace)
    assert metrics["total_calls"] == 0
    assert metrics["success_rate"] is None
    assert metrics["by_tool"] == {}


def test_aggregate_tool_call_metrics_combines_tasks(tmp_path: Path) -> None:
    t1 = compute_tool_call_metrics(_write_jsonl(tmp_path / "t1.jsonl", [
        {"type": "tool_call", "callId": "1", "tool": "bash", "input": {}},
        {"type": "tool_result", "callId": "1", "status": "completed", "result": "ok"},
    ]))
    t2 = compute_tool_call_metrics(_write_jsonl(tmp_path / "t2.jsonl", [
        {"type": "tool_call", "callId": "1", "tool": "bash", "input": {}},
        {"type": "tool_result", "callId": "1", "status": "completed", "result": "err\n[exit code: 2]"},
        {"type": "tool_call", "callId": "2", "tool": "read", "input": {}},
        {"type": "tool_result", "callId": "2", "status": "completed", "result": "ok"},
    ]))
    summary = aggregate_tool_call_metrics([t1, t2])
    assert summary["tasks_counted"] == 2
    assert summary["total_calls"] == 3
    assert summary["succeeded_calls"] == 2
    assert summary["failed_calls"] == 1
    assert summary["micro_success_rate"] == pytest.approx(2 / 3)
    assert summary["macro_success_rate"] == pytest.approx((1.0 + 0.5) / 2)
    assert summary["by_tool"]["bash"]["calls"] == 2
    assert summary["by_tool"]["bash"]["failed"] == 1
