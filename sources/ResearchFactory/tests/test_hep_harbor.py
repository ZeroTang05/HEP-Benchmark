"""Harbor 题包导出器、Verifier、自定义 Agent 与产物回流契约测试。"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import tomllib

from harbor.models.task.config import TaskConfig as HarborTaskConfig
from harbor.models.trajectories import Trajectory
import pytest

from researchfactory.taskgen.agents.hep_harbor_agent import (
    DeepSeekHarnessHarborAgent,
    events_to_atif_trajectory,
    resolve_docker_upstream_proxy,
)
from researchfactory.taskgen.tasks.researchclawbench.hep_evaluator import CONTRACT as EVALUATOR
from researchfactory.taskgen.tasks.researchclawbench.hep_harbor import (
    collect_harbor_trial_outputs,
    export_harbor_dataset,
    export_harbor_task,
    resolve_allowed_hosts,
    sanitize_harbor_task_name,
)
from researchfactory.taskgen.tasks.researchclawbench.hep_harbor_verify import run_verifier


def _make_sample_rcb_task(root: Path) -> Path:
    """构造最小完整且合法的 RCB HEP 题包目录用于导出与评分校验测试。"""
    task_root = root / "doi_10.1000_test--sample-fit" / "task"
    (task_root / "data").mkdir(parents=True)
    (task_root / "related_work").mkdir(parents=True)
    (task_root / "target_study" / "evaluator").mkdir(parents=True)

    (task_root / "data" / "flux.csv").write_text("rigidity_gv,flux,err\n10.0,1.25,0.05\n", encoding="utf-8")
    (task_root / "related_work" / "prior.pdf").write_bytes(b"%PDF-1.4\n%test\n")
    (task_root / "task_info.json").write_text(
        json.dumps(
            {
                "hep_data_contract": "v1",
                "task": "Fit the differential flux and output results.json.",
                "data": [
                    {
                        "name": "flux.csv",
                        "path": "./data/flux.csv",
                        "type": "measurement_data",
                        "description": "Sample flux table",
                    }
                ],
                "hep_task": {
                    "primary_task_type": "data_analysis",
                    "difficulty": "applied",
                    "observable": "proton_flux",
                },
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (task_root / "target_study" / "paper.pdf").write_bytes(b"%PDF-1.4\n%secret-target-paper\n")
    (task_root / "target_study" / "evaluator" / "schema.json").write_text(
        json.dumps(
            {
                "schema_version": "researchfactory.hep_evaluator.v1",
                "required_outputs": [
                    {
                        "path": "results.json",
                        "format": "json",
                        "required_keys": ["slope"],
                        "description": "Fitted spectral slope JSON output",
                    }
                ],
                "numeric_checks": [
                    {
                        "name": "slope",
                        "output": "results.json",
                        "json_pointer": "/slope",
                        "reference": "ref_slope",
                        "abs_tolerance": 0.01,
                    }
                ],
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    (task_root / "target_study" / "evaluator" / "reference.json").write_text(
        json.dumps(
            {
                "schema_version": "researchfactory.hep_evaluator_reference.v1",
                "values": {"ref_slope": -2.75},
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return task_root


def test_sanitize_harbor_task_name_and_allowlist(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEEPSEEK_BASE_URL", raising=False)
    monkeypatch.delenv("HEP_SANDBOX_UPSTREAM_PROXY", raising=False)
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:17907")

    assert sanitize_harbor_task_name("doi_10.1103_PhysRevLett.123..181102--he-ratio") == (
        "hep/doi_10.1103_PhysRevLett.123.181102--he-ratio"
    )
    # 未显式配置 HEP_SANDBOX_UPSTREAM_PROXY 时绝不自动暴露宿主机回环代理，避免绕过 allowlist。
    assert resolve_docker_upstream_proxy() is None
    hosts = resolve_allowed_hosts("https://api.minimaxi.com/anthropic")
    assert hosts == ["api.minimaxi.com"]

    # 显式配置时才转换回环地址为 host.docker.internal。
    assert resolve_docker_upstream_proxy("http://127.0.0.1:17907") == "http://host.docker.internal:17907"
    assert resolve_docker_upstream_proxy("none") is None


def test_export_harbor_task_layout_security_and_verifier_parity(tmp_path: Path) -> None:
    task_root = _make_sample_rcb_task(tmp_path / "reviewed")
    oracle_dir = tmp_path / "oracle_sol"
    oracle_dir.mkdir()
    (oracle_dir / "results.json").write_text(json.dumps({"slope": -2.751}) + "\n", encoding="utf-8")

    exported = export_harbor_task(
        task_root,
        tmp_path / "harbor_out" / "sample-fit",
        task_name="doi_10.1000_test--sample-fit",
        allowed_hosts=["api.minimaxi.com"],
        oracle_solution_dir=oracle_dir,
    )

    # 公开环境绝不包含 target_study，隐藏评分器仅位于 tests/。
    assert not (exported / "environment/task/target_study").exists()
    assert not (exported / "tests/target_study/paper.pdf").exists()
    assert (exported / "environment/task/task_info.json").is_file()
    assert (exported / "environment/output_contract.json").is_file()
    assert (exported / "solution/solve.sh").is_file()
    assert (exported / "tests/test.sh").is_file()
    assert (exported / "tests/hep_verify.py").is_file()

    # task.toml 必须通过 Harbor Pydantic TaskConfig 严格校验。
    raw_toml = tomllib.loads((exported / "task.toml").read_text(encoding="utf-8"))
    parsed_cfg = HarborTaskConfig.model_validate(raw_toml)
    assert parsed_cfg.agent.network_mode == "allowlist"
    assert parsed_cfg.agent.allowed_hosts == ["api.minimaxi.com"]
    assert parsed_cfg.verifier.network_mode == "no-network"
    assert parsed_cfg.environment.network_mode == "no-network"
    assert len(parsed_cfg.environment.mcp_servers) == 1
    assert parsed_cfg.environment.mcp_servers[0].command == "root-mcp"

    # 运行独立 Verifier 并核对与宿主机 hep_evaluator.py 逐字段一致。
    ws = tmp_path / "container_ws"
    shutil.copytree(exported / "environment/task", ws / "task")
    shutil.copy2(exported / "environment/output_contract.json", ws / "output_contract.json")
    shutil.copytree(oracle_dir, ws / "solution")
    ev_harbor, reward = run_verifier(
        tests_root=exported / "tests",
        workspace_root=ws,
        logs_verifier_dir=tmp_path / "logs_ok",
    )
    ev_host = EVALUATOR.evaluate(task_root, ws / "solution").to_dict()
    assert ev_harbor == ev_host
    assert reward["reward"] == 1.0
    assert reward["deterministic_passed"] == 1
    assert reward["public_inputs_intact"] == 1
    assert all(type(v) in (int, float) for v in reward.values())

    # 篡改公开输入必须触发防篡改归零。
    (ws / "output_contract.json").write_text('{"tampered": true}\n', encoding="utf-8")
    ev_tamper, reward_tamper = run_verifier(
        tests_root=exported / "tests",
        workspace_root=ws,
        logs_verifier_dir=tmp_path / "logs_tamper",
    )
    assert ev_tamper["passed"] is False
    assert ev_tamper["score"] == 0.0
    assert reward_tamper["reward"] == 0.0
    assert reward_tamper["public_inputs_intact"] == 0


def test_export_harbor_dataset_writes_manifest(tmp_path: Path) -> None:
    review_root = tmp_path / "reviewed"
    task_root = _make_sample_rcb_task(review_root)
    (task_root.parent / "_meta.json").write_text(
        json.dumps({"status": "ok", "validation_ok": True}),
        encoding="utf-8",
    )
    out_root = tmp_path / "dataset"
    summary = export_harbor_dataset(
        review_root,
        out_root,
        allowed_hosts=["api.minimaxi.com"],
    )
    assert summary["task_count"] == 1
    assert (out_root / "dataset.toml").is_file()
    assert (out_root / "export_manifest.json").is_file()


def test_harbor_agent_request_env_and_atif_conversion(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINIMAX_API_KEY", "sk-test-secret-do-not-write-to-json")
    monkeypatch.delenv("HEP_SANDBOX_UPSTREAM_PROXY", raising=False)
    agent = DeepSeekHarnessHarborAgent(
        logs_dir=tmp_path / "agent_logs",
        model_name="MiniMax-M3.1-Flash",
        provider="hep-minimax",
        api="anthropic-messages",
        dsh_base_url="https://api.minimaxi.com/anthropic",
        api_key_env="MINIMAX_API_KEY",
        enable_root_mcp=True,
    )
    req = agent.build_container_request("Solve this HEP task.")
    req_text = json.dumps(req)
    assert "sk-test-secret-do-not-write-to-json" not in req_text
    assert req["workspace"] == "/workspace"
    assert req["trace_dir"] == "/logs/agent"
    assert req["enable_root_mcp"] is True

    exec_env = agent.build_exec_env()
    assert exec_env["MINIMAX_API_KEY"] == "sk-test-secret-do-not-write-to-json"
    assert exec_env["HTTP_PROXY"] == ""
    assert exec_env["HTTPS_PROXY"] == ""

    events_path = tmp_path / "events.jsonl"
    sample_events = [
        {"type": "session", "sessionId": "sess-123"},
        {"type": "thinking", "text": "Inspecting ROOT file."},
        {"type": "tool_call", "callId": "c1", "tool": "mcp__root__inspect_file", "args": {"path": "data/a.root"}},
        {"type": "tool_result", "callId": "c1", "status": "completed", "result": "TTree: he_flux_periods"},
        {"type": "status", "phase": "step_end", "turn": 1, "step": 1, "usage": {"inputTokens": 120, "outputTokens": 45}},
        {"type": "final", "text": "Done.", "reason": {"kind": "completed"}},
    ]
    events_path.write_text("\n".join(json.dumps(e) for e in sample_events) + "\n", encoding="utf-8")
    traj = events_to_atif_trajectory(events_path, model_name="MiniMax-M3.1-Flash")
    assert traj is not None
    reparsed = Trajectory.model_validate_json(traj.model_dump_json())
    assert reparsed.session_id == "sess-123"
    assert len(reparsed.steps) >= 1
    assert reparsed.final_metrics is not None
    assert reparsed.final_metrics.total_prompt_tokens == 120
    assert reparsed.final_metrics.total_completion_tokens == 45


def test_collect_harbor_trial_outputs_maps_to_hep_layout(tmp_path: Path) -> None:
    trial_dir = tmp_path / "trial"
    (trial_dir / "artifacts/solution").mkdir(parents=True)
    (trial_dir / "agent").mkdir(parents=True)
    (trial_dir / "verifier").mkdir(parents=True)
    (trial_dir / "artifacts/solution/results.json").write_text('{"slope": -2.75}\n', encoding="utf-8")
    (trial_dir / "agent/deepseek_harness_events.jsonl").write_text('{"type":"final","text":"ok"}\n', encoding="utf-8")
    (trial_dir / "agent/trajectory.json").write_text('{"schema_version":"ATIF-v1.8"}\n', encoding="utf-8")
    (trial_dir / "agent/deepseek_harness_result.json").write_text(
        json.dumps({"status": "completed", "event_count": 1, "final_message": "ok"}),
        encoding="utf-8",
    )
    (trial_dir / "verifier/evaluation.json").write_text('{"score": 1.0, "passed": true}\n', encoding="utf-8")
    (trial_dir / "verifier/reward.json").write_text('{"reward": 1.0}\n', encoding="utf-8")
    (trial_dir / "result.json").write_text('{"trial_name": "t1"}\n', encoding="utf-8")

    ws = tmp_path / "solver_ws"
    trace_dir = ws / "agent_trace"
    payload = collect_harbor_trial_outputs(trial_dir=trial_dir, workspace=ws, trace_dir=trace_dir)

    assert payload["sandbox_backend"] == "harbor"
    assert payload["harbor_reward"] == {"reward": 1.0}
    assert (ws / "solution/results.json").is_file()
    assert (trace_dir / "deepseek_harness_events.jsonl").is_file()
    assert (trace_dir / "trajectory.json").is_file()
    assert (trace_dir / "harbor_evaluation.json").is_file()
    assert (trace_dir / "harbor_trial/reward.json").is_file()
