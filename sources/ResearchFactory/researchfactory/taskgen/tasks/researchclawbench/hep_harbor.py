"""基于 Harbor (harbor-framework/harbor) 的 HEP 题包导出器与沙箱评测调度运行时。

该模块承担两项核心职责：
1. 确定性导出器（RCB -> Harbor）：将已审校通过的 `reviewed/<task>/task/` 题包转换为标准
   Harbor 目录（`instruction.md`、`task.toml`、`environment/`、`tests/` 及可选 `solution/`），
   通过 Harbor Pydantic `TaskConfig.model_validate` 在导出期即强校验配置合法性。
2. 评测调度与产物回流：通过 Harbor Python SDK (`Job.create` / `JobConfig`) 在本地 Docker
   或云端沙箱（`daytona` / `modal` 等）中运行 `DeepSeekHarnessHarborAgent` 与 `Verifier`，
   并将产出的 `solution/`、`deepseek_harness_events.jsonl`、ATIF `trajectory.json` 与
   `evaluation.json` 无缝映射回现有 HEP 批次目录契约。
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
from typing import Any, Iterable, Mapping
from urllib.parse import urlsplit
import uuid

from harbor.job import Job
from harbor.models.environment_type import EnvironmentType
from harbor.models.job.config import JobConfig
from harbor.models.task.config import TaskConfig as HarborTaskConfig
from harbor.models.trial.config import (
    AgentConfig as HarborTrialAgentConfig,
    EnvironmentConfig as HarborTrialEnvironmentConfig,
    TaskConfig as HarborTrialTaskConfig,
)

from researchfactory.taskgen.agents.hep_harbor_agent import (
    DeepSeekHarnessHarborAgent,
    resolve_docker_upstream_proxy,
)
from researchfactory.taskgen.core.types import AgentResult
from researchfactory.taskgen.tasks.researchclawbench.contract import CONTRACT
from researchfactory.taskgen.tasks.researchclawbench.hep_evaluator import (
    CONTRACT as EVALUATOR,
    MIN_FIGURE_PIXELS,
)
from researchfactory.taskgen.tasks.researchclawbench.hep_harbor_verify import collect_public_manifest
from researchfactory.utils.storage import atomic_write_json

DEFAULT_SANDBOX_IMAGE = "hep-root-sandbox:latest"
HARBOR_AGENT_IMPORT_PATH = (
    "researchfactory.taskgen.agents.hep_harbor_agent:DeepSeekHarnessHarborAgent"
)
ROOT_MCP_CONTAINER_ARGS = [
    "--data-path", "/workspace",
    "--allowed-root", "/workspace",
    "--allowed-root", "/tmp",
    "--export-path", "/tmp/root_mcp_output",
    "--root-workdir", "/tmp/root_mcp_native",
    "--root-timeout", "150",
    "--log-level", "ERROR",
    "--no-allow-remote",
    "--enable-root",
]

_SAFE_SLUG_RE = re.compile(r"[^a-zA-Z0-9._-]+")
_MULTI_DOT_RE = re.compile(r"\.{2,}")


def sanitize_harbor_task_name(workspace_name: str, *, org: str = "hep") -> str:
    """将 HEP 任务目录名规整为合法的 Harbor `org/name` 标识。"""
    raw = _SAFE_SLUG_RE.sub("-", workspace_name.strip()).strip(".-_")
    raw = _MULTI_DOT_RE.sub(".", raw)
    if not raw:
        raw = "task"
    if len(raw) > 96:
        raw = raw[:96].rstrip(".-_")
    return f"{org}/{raw}"


def resolve_allowed_hosts(
    base_url: str = "",
    *,
    extra_hosts: Iterable[str] = (),
    upstream_proxy: str | None = None,
) -> list[str]:
    """解析 Harbor `[agent].allowed_hosts` 域名白名单，仅放行当前推理端点与必要上游代理。"""
    hosts: list[str] = []

    def _add(host: str | None) -> None:
        cleaned = (host or "").strip()
        if cleaned and cleaned not in hosts:
            hosts.append(cleaned)

    effective_url = (base_url or os.environ.get("DEEPSEEK_BASE_URL") or "").strip()
    if effective_url:
        parsed = urlsplit(effective_url if "://" in effective_url else f"https://{effective_url}")
        _add(parsed.hostname)
    else:
        _add("api.deepseek.com")

    for item in extra_hosts:
        _add(item)

    proxy = resolve_docker_upstream_proxy(upstream_proxy)
    if proxy:
        parsed_proxy = urlsplit(proxy)
        _add(parsed_proxy.hostname)

    if not hosts:
        raise ValueError("allowlist 模式下至少需要一个合法的模型推理域名")
    return hosts


def _public_output_contract(task_root: Path) -> dict[str, Any]:
    """提取公开输出格式契约，不暴露隐藏参考答案或容差。"""
    schema, _reference = EVALUATOR.load_spec(task_root)
    return {
        "schema_version": "researchfactory.hep_public_output_contract.v1",
        "required_outputs": [
            {key: item[key] for key in ("path", "format", "required_keys") if key in item}
            for item in schema["required_outputs"]
        ],
        "numeric_fields": [
            {"output": item["output"], "json_pointer": item["json_pointer"]}
            for item in schema.get("numeric_checks", [])
        ],
        "figure_min_pixels_per_axis": MIN_FIGURE_PIXELS,
    }


def _render_instruction_md(task_root: Path, *, solver_policy: str) -> str:
    """合并 SOLVER_POLICY 与公开题面，生成标准 Harbor `instruction.md`。"""
    task_info = json.loads((task_root / "task_info.json").read_text(encoding="utf-8"))
    task_text = str(task_info.get("task") or "").strip()
    data_items = task_info.get("data") or []
    data_lines = [
        f"- `{item.get('path')}` ({item.get('type', 'data')}): {item.get('description') or item.get('name') or ''}".rstrip()
        for item in data_items
        if isinstance(item, dict)
    ]
    data_block = "\n".join(data_lines) if data_lines else "- (No staged data files; qualitative task)"
    return (
        f"{solver_policy.strip()}\n\n"
        "## Staged Public Task\n\n"
        "All public inputs are mounted read-only under `/workspace/task/` and `/workspace/output_contract.json`.\n"
        "Write all required deliverables inside `/workspace/solution/`.\n\n"
        "### Public Data Files\n\n"
        f"{data_block}\n\n"
        "### Research Task Statement\n\n"
        f"{task_text}\n"
    )


def _stage_verifier_modules(tests_dir: Path) -> None:
    """将 `hep_rubric.py` 与 `hep_evaluator.py` 复制进 `tests/rf_eval/`，确保题包完全自包含。"""
    src_pkg_dir = Path(__file__).resolve().parent
    rf_pkg_dir = tests_dir / "rf_eval" / "researchfactory" / "taskgen" / "tasks" / "researchclawbench"
    rf_pkg_dir.mkdir(parents=True, exist_ok=True)
    for ancestor in (
        tests_dir / "rf_eval" / "researchfactory",
        tests_dir / "rf_eval" / "researchfactory" / "taskgen",
        tests_dir / "rf_eval" / "researchfactory" / "taskgen" / "tasks",
        rf_pkg_dir,
    ):
        (ancestor / "__init__.py").write_text("", encoding="utf-8")
    shutil.copy2(src_pkg_dir / "hep_rubric.py", rf_pkg_dir / "hep_rubric.py")
    shutil.copy2(src_pkg_dir / "hep_evaluator.py", rf_pkg_dir / "hep_evaluator.py")
    shutil.copy2(src_pkg_dir / "hep_harbor_verify.py", tests_dir / "hep_verify.py")


def export_harbor_task(
    task_root: Path,
    dest_dir: Path,
    *,
    task_name: str | None = None,
    allowed_hosts: Iterable[str] | None = None,
    timeout_sec: float = 1800.0,
    verifier_timeout_sec: float = 300.0,
    cpus: int | None = None,
    memory_mb: int | None = None,
    base_image: str | None = None,
    enable_mcp_servers: bool = True,
    oracle_solution_dir: Path | None = None,
    solver_policy: str | None = None,
) -> Path:
    """将单道已审校通过的 RCB 任务包导出为标准 Harbor 题包目录。"""
    task_root = task_root.resolve()
    if not (task_root / "task_info.json").is_file():
        raise FileNotFoundError(f"缺少 task_info.json：{task_root}")

    if solver_policy is None:
        from researchfactory.taskgen.tasks.researchclawbench.hep_assessment import SOLVER_POLICY

        solver_policy = SOLVER_POLICY

    workspace_name = task_name or task_root.parent.name
    dest_dir = dest_dir.resolve()
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)

    # 1. 公开环境层（仅包含公开 task/ 与 output_contract.json，严禁包含 target_study/）
    env_dir = dest_dir / "environment"
    env_dir.mkdir()
    public_task_dir = env_dir / "task"
    CONTRACT.export_public(task_root, public_task_dir)
    contract_payload = _public_output_contract(task_root)
    atomic_write_json(env_dir / "output_contract.json", contract_payload)

    effective_image = (
        base_image
        or os.environ.get("HEP_ROOT_SANDBOX_IMAGE")
        or DEFAULT_SANDBOX_IMAGE
    ).strip()
    dockerfile_text = (
        f"FROM {effective_image}\n"
        "WORKDIR /workspace\n"
        "COPY task /workspace/task\n"
        "COPY output_contract.json /workspace/output_contract.json\n"
        "RUN mkdir -p /workspace/solution && chmod -R a-w /workspace/task /workspace/output_contract.json\n"
    )
    (env_dir / "Dockerfile").write_text(dockerfile_text, encoding="utf-8")

    # 2. instruction.md
    (dest_dir / "instruction.md").write_text(
        _render_instruction_md(task_root, solver_policy=solver_policy),
        encoding="utf-8",
    )

    # 3. 隐藏 Verifier 测试层（仅在 Agent 退出后由 Harbor 注入 /tests/）
    tests_dir = dest_dir / "tests"
    tests_dir.mkdir()
    public_manifest = collect_public_manifest(env_dir)
    atomic_write_json(tests_dir / "public_manifest.json", public_manifest)

    hidden_eval_src = task_root / "target_study" / "evaluator"
    hidden_eval_dst = tests_dir / "target_study" / "evaluator"
    hidden_eval_dst.mkdir(parents=True, exist_ok=True)
    for fname in ("schema.json", "reference.json"):
        src_file = hidden_eval_src / fname
        if not src_file.is_file():
            raise FileNotFoundError(f"缺少隐藏评分规格文件：{src_file}")
        shutil.copy2(src_file, hidden_eval_dst / fname)
    for optional_name in ("checklist.json", "package_contract.json"):
        opt_src = task_root / "target_study" / optional_name
        if opt_src.is_file():
            shutil.copy2(opt_src, tests_dir / "target_study" / optional_name)

    _stage_verifier_modules(tests_dir)
    test_sh_path = tests_dir / "test.sh"
    test_sh_path.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "mkdir -p /logs/verifier\n"
        "python3 /tests/hep_verify.py --tests-root /tests --workspace-root /workspace --logs-dir /logs/verifier\n",
        encoding="utf-8",
    )
    os.chmod(test_sh_path, 0o755)

    # 4. 可选 Oracle 正对照脚本（仅在 --agent oracle 时由 Harbor 注入 /solution/）
    if oracle_solution_dir is not None:
        oracle_src = oracle_solution_dir.resolve()
        if not oracle_src.is_dir():
            raise FileNotFoundError(f"Oracle 参考答案目录不存在：{oracle_src}")
        sol_dir = dest_dir / "solution"
        assets_dir = sol_dir / "assets"
        shutil.copytree(oracle_src, assets_dir)
        solve_sh = sol_dir / "solve.sh"
        solve_sh.write_text(
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            "mkdir -p /workspace/solution\n"
            "cp -r /solution/assets/. /workspace/solution/\n",
            encoding="utf-8",
        )
        os.chmod(solve_sh, 0o755)

    # 5. task.toml（通过 Harbor Pydantic TaskConfig 强校验后序列化）
    task_info = json.loads((task_root / "task_info.json").read_text(encoding="utf-8"))
    hep_task = task_info.get("hep_task") or {}
    has_root_inputs = any(
        str(item.get("path", "")).lower().endswith(".root")
        for item in (task_info.get("data") or [])
        if isinstance(item, dict)
    )
    effective_cpus = int(cpus if cpus is not None else os.environ.get("HEP_SOLVER_SANDBOX_CPU", "4"))
    effective_mem_mb = int(memory_mb if memory_mb is not None else os.environ.get("HEP_SOLVER_SANDBOX_MEMORY_MB", "8192"))
    hosts = list(allowed_hosts) if allowed_hosts is not None else resolve_allowed_hosts()

    env_cfg_dict: dict[str, Any] = {
        "os": "linux",
        "cpus": effective_cpus,
        "memory_mb": effective_mem_mb,
        "gpus": 0,
        "network_mode": "no-network",
    }
    if enable_mcp_servers:
        env_cfg_dict["mcp_servers"] = [
            {
                "name": "root",
                "transport": "stdio",
                "command": "root-mcp",
                "args": list(ROOT_MCP_CONTAINER_ARGS),
            }
        ]

    agent_cfg_dict: dict[str, Any] = {
        "timeout_sec": float(timeout_sec),
        "network_mode": "allowlist" if hosts else "no-network",
    }
    if hosts:
        agent_cfg_dict["allowed_hosts"] = hosts

    raw_task_cfg = {
        "schema_version": "1.4",
        "artifacts": [
            {
                "source": "/workspace/solution",
                "destination": "solution",
            }
        ],
        "task": {
            "name": sanitize_harbor_task_name(workspace_name),
            "version": "1.0.0",
            "description": str(hep_task.get("observable") or workspace_name)[:200],
        },
        "metadata": {
            "hep_workspace_name": workspace_name,
            "primary_task_type": str(hep_task.get("primary_task_type") or ""),
            "difficulty": str(hep_task.get("difficulty") or ""),
            "has_root_inputs": has_root_inputs,
        },
        "environment": env_cfg_dict,
        "agent": agent_cfg_dict,
        "verifier": {
            "timeout_sec": float(verifier_timeout_sec),
            "network_mode": "no-network",
        },
    }
    validated = HarborTaskConfig.model_validate(raw_task_cfg)
    (dest_dir / "task.toml").write_text(validated.model_dump_toml(), encoding="utf-8")
    return dest_dir


def export_harbor_dataset(
    review_root: Path,
    output_root: Path,
    *,
    task_names: list[str] | None = None,
    limit: int | None = None,
    allowed_hosts: Iterable[str] | None = None,
    timeout_sec: float = 1800.0,
    cpus: int | None = None,
    memory_mb: int | None = None,
    base_image: str | None = None,
    enable_mcp_servers: bool = True,
) -> dict[str, Any]:
    """批量导出审校通过的 HEP 题库为 Harbor 题包集，并写出 `dataset.toml` 清单。"""
    review_root = review_root.resolve()
    output_root = output_root.resolve()
    if not review_root.is_dir():
        raise FileNotFoundError(f"审校目录不存在：{review_root}")

    selected = set(task_names) if task_names else None
    exported: list[dict[str, Any]] = []
    output_root.mkdir(parents=True, exist_ok=True)
    for meta_path in sorted(review_root.glob("*/_meta.json")):
        ws = meta_path.parent
        if selected is not None and ws.name not in selected:
            continue
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("status") != "ok" or meta.get("validation_ok") is not True:
            continue
        task_root = ws / "task"
        if not (task_root / "task_info.json").is_file():
            continue
        target_dir = export_harbor_task(
            task_root,
            output_root / ws.name,
            task_name=ws.name,
            allowed_hosts=allowed_hosts,
            timeout_sec=timeout_sec,
            cpus=cpus,
            memory_mb=memory_mb,
            base_image=base_image,
            enable_mcp_servers=enable_mcp_servers,
        )
        exported.append(
            {
                "workspace": ws.name,
                "harbor_name": sanitize_harbor_task_name(ws.name),
                "path": str(target_dir),
            }
        )
        if limit is not None and len(exported) >= limit:
            break

    if not exported:
        raise ValueError(f"未在 {review_root} 中找到可导出的已审校通过任务包")

    manifest_lines = [
        'schema_version = "1.0"',
        'name = "hep-benchmark"',
        "",
    ]
    for item in exported:
        manifest_lines.extend(
            [
                "[[tasks]]",
                f'name = {json.dumps(item["harbor_name"])}',
                f'path = {json.dumps(item["workspace"])}',
                "",
            ]
        )
    (output_root / "dataset.toml").write_text("\n".join(manifest_lines), encoding="utf-8")
    summary = {
        "schema_version": "researchfactory.hep_harbor_export.v1",
        "review_root": str(review_root),
        "output_root": str(output_root),
        "task_count": len(exported),
        "tasks": exported,
    }
    atomic_write_json(output_root / "export_manifest.json", summary)
    return summary


def _locate_trial_dir(job_dir: Path, trial_uri: str | None = None) -> Path:
    """从 Harbor Job 目录中定位单次 Trial 输出目录。"""
    if trial_uri:
        parsed = urlsplit(trial_uri)
        if parsed.scheme == "file" and parsed.path:
            candidate = Path(parsed.path)
            if candidate.is_dir():
                return candidate
        candidate = Path(trial_uri)
        if candidate.is_dir():
            return candidate
    trial_dirs = sorted(
        p for p in job_dir.iterdir()
        if p.is_dir() and (p / "result.json").is_file()
    )
    if not trial_dirs:
        raise FileNotFoundError(f"未在 Harbor Job 目录中找到 Trial 结果：{job_dir}")
    return trial_dirs[0]


def collect_harbor_trial_outputs(
    *,
    trial_dir: Path,
    workspace: Path,
    trace_dir: Path,
) -> dict[str, Any]:
    """将 Harbor Trial 目录中的交付物、事件流、ATIF 轨迹与验证结果回流至 HEP 标准目录布局。"""
    workspace.mkdir(parents=True, exist_ok=True)
    trace_dir.mkdir(parents=True, exist_ok=True)

    # 1. 回流 solution/
    solution_dst = workspace / "solution"
    solution_src = trial_dir / "artifacts" / "solution"
    if solution_dst.exists():
        shutil.rmtree(solution_dst)
    if solution_src.is_dir():
        shutil.copytree(solution_src, solution_dst)
    else:
        solution_dst.mkdir(parents=True, exist_ok=True)

    # 2. 回流 Agent 原始事件流、ATIF 轨迹与 stderr
    agent_dir = trial_dir / "agent"
    events_dst = trace_dir / "deepseek_harness_events.jsonl"
    if (agent_dir / "deepseek_harness_events.jsonl").is_file():
        shutil.copy2(agent_dir / "deepseek_harness_events.jsonl", events_dst)
    if (agent_dir / "trajectory.json").is_file():
        shutil.copy2(agent_dir / "trajectory.json", trace_dir / "trajectory.json")
    if (agent_dir / "deepseek_harness_stderr.log").is_file():
        shutil.copy2(agent_dir / "deepseek_harness_stderr.log", trace_dir / "deepseek_harness_stderr.log")
    if (agent_dir / "deepseek_harness_model.patch.yml").is_file():
        shutil.copy2(agent_dir / "deepseek_harness_model.patch.yml", trace_dir / "deepseek_harness_model.patch.yml")

    # 3. 归档 Harbor Trial 元数据与 Verifier 产物
    harbor_archive = trace_dir / "harbor_trial"
    harbor_archive.mkdir(parents=True, exist_ok=True)
    if (trial_dir / "result.json").is_file():
        shutil.copy2(trial_dir / "result.json", harbor_archive / "result.json")
    verifier_dir = trial_dir / "verifier"
    harbor_eval_dst = trace_dir / "harbor_evaluation.json"
    if (verifier_dir / "evaluation.json").is_file():
        shutil.copy2(verifier_dir / "evaluation.json", harbor_eval_dst)
        shutil.copy2(verifier_dir / "evaluation.json", harbor_archive / "evaluation.json")
    reward_data: dict[str, Any] | None = None
    if (verifier_dir / "reward.json").is_file():
        shutil.copy2(verifier_dir / "reward.json", harbor_archive / "reward.json")
        reward_data = json.loads((verifier_dir / "reward.json").read_text(encoding="utf-8"))
    if (verifier_dir / "test-stdout.txt").is_file():
        shutil.copy2(verifier_dir / "test-stdout.txt", harbor_archive / "test-stdout.txt")

    # 4. 构造并写入宿主机侧 deepseek_harness_result.json
    result_src = agent_dir / "deepseek_harness_result.json"
    result_dst = workspace / "deepseek_harness_result.json"
    if result_src.is_file():
        result_payload = json.loads(result_src.read_text(encoding="utf-8"))
    else:
        result_payload = {
            "schema_version": "researchfactory.deepseek_harness_result.v1",
            "status": "failed",
            "message": f"Harbor Trial 未产出 deepseek_harness_result.json ({trial_dir})",
        }
    result_payload["events_path"] = str(events_dst)
    result_payload["stderr_path"] = str(trace_dir / "deepseek_harness_stderr.log")
    result_payload["sandbox_backend"] = "harbor"
    result_payload["harbor_trial_dir"] = str(harbor_archive)
    if (trace_dir / "trajectory.json").is_file():
        result_payload["trajectory_path"] = str(trace_dir / "trajectory.json")
    if harbor_eval_dst.is_file():
        result_payload["harbor_evaluation_path"] = str(harbor_eval_dst)
    if reward_data is not None:
        result_payload["harbor_reward"] = reward_data
    atomic_write_json(result_dst, result_payload)
    return result_payload


def _build_harbor_agent_config(request: Mapping[str, Any], *, timeout: int) -> HarborTrialAgentConfig:
    """根据 DeepSeek Harness 请求对象构造 Harbor Trial AgentConfig。"""
    base_url = str(request.get("base_url") or os.environ.get("DEEPSEEK_BASE_URL") or "").strip()
    api_key_env = str(request.get("api_key_env") or os.environ.get("DEEPSEEK_API_KEY_ENV") or "DEEPSEEK_API_KEY").strip()
    upstream_proxy = request.get("upstream_proxy")
    if upstream_proxy is None and os.environ.get("HEP_SANDBOX_UPSTREAM_PROXY"):
        upstream_proxy = os.environ.get("HEP_SANDBOX_UPSTREAM_PROXY")
    allowed = resolve_allowed_hosts(base_url, upstream_proxy=upstream_proxy)
    agent_kwargs: dict[str, Any] = {
        "provider": str(request.get("provider") or "deepseek-official"),
        "api": str(request.get("api") or ""),
        "dsh_base_url": base_url,
        "api_key_env": api_key_env,
        "reasoning_effort": str(request.get("reasoning_effort") or ""),
        "input_modalities": list(request.get("input_modalities") or ["text"]),
        "max_turns": int(request.get("max_turns") or 120),
        "timeout_seconds": int(timeout),
        "enable_root_mcp": bool(request.get("enable_root_mcp", True)),
        "permission_mode": str(request.get("permission_mode") or "danger-full-access"),
        "target_id": str(request.get("target_id") or "public-hep-task"),
        "task_type": str(request.get("task_type") or "hep_solver"),
        "runtime_profile": str(request.get("runtime_profile") or "hep-rcb"),
    }
    if request.get("context_window") is not None:
        agent_kwargs["context_window"] = int(request["context_window"])
    if upstream_proxy is not None:
        agent_kwargs["upstream_proxy"] = str(upstream_proxy)

    return HarborTrialAgentConfig(
        import_path=HARBOR_AGENT_IMPORT_PATH,
        model_name=str(request["model"]),
        skip_model_parsing=True,
        override_timeout_sec=float(timeout) + 60.0,
        extra_allowed_hosts=allowed,
        kwargs=agent_kwargs,
    )


def _export_public_only_harbor_task(
    workspace: Path,
    dest_dir: Path,
    *,
    prompt: str,
    allowed_hosts: list[str],
    timeout: int,
) -> Path:
    """在缺少原 task_root 时，从已暂存公开工作区构造仅包含公开输入的 Harbor 题包（空 Verifier 占位）。"""
    dest_dir.mkdir(parents=True, exist_ok=True)
    env_dir = dest_dir / "environment"
    env_dir.mkdir()
    shutil.copytree(workspace / "task", env_dir / "task")
    shutil.copy2(workspace / "output_contract.json", env_dir / "output_contract.json")
    effective_image = (os.environ.get("HEP_ROOT_SANDBOX_IMAGE") or DEFAULT_SANDBOX_IMAGE).strip()
    (env_dir / "Dockerfile").write_text(
        f"FROM {effective_image}\n"
        "WORKDIR /workspace\n"
        "COPY task /workspace/task\n"
        "COPY output_contract.json /workspace/output_contract.json\n"
        "RUN mkdir -p /workspace/solution && chmod -R a-w /workspace/task /workspace/output_contract.json\n",
        encoding="utf-8",
    )
    (dest_dir / "instruction.md").write_text(prompt, encoding="utf-8")
    tests_dir = dest_dir / "tests"
    tests_dir.mkdir()
    test_sh = tests_dir / "test.sh"
    test_sh.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "mkdir -p /logs/verifier\n"
        'printf \'{"reward": 1.0}\\n\' > /logs/verifier/reward.json\n',
        encoding="utf-8",
    )
    os.chmod(test_sh, 0o755)
    raw_cfg = {
        "schema_version": "1.4",
        "artifacts": [{"source": "/workspace/solution", "destination": "solution"}],
        "task": {"name": sanitize_harbor_task_name(workspace.name)},
        "environment": {
            "os": "linux",
            "cpus": int(os.environ.get("HEP_SOLVER_SANDBOX_CPU", "4")),
            "memory_mb": int(os.environ.get("HEP_SOLVER_SANDBOX_MEMORY_MB", "8192")),
            "gpus": 0,
            "network_mode": "no-network",
        },
        "agent": {
            "timeout_sec": float(timeout),
            "network_mode": "allowlist",
            "allowed_hosts": allowed_hosts,
        },
        "verifier": {"timeout_sec": 120.0, "network_mode": "no-network"},
    }
    validated = HarborTaskConfig.model_validate(raw_cfg)
    (dest_dir / "task.toml").write_text(validated.model_dump_toml(), encoding="utf-8")
    return dest_dir


async def _execute_harbor_job(job_config: JobConfig) -> Any:
    """异步创建并运行 Harbor Job。"""
    job = await Job.create(job_config)
    return await job.run()


def run_in_harbor(
    request: Mapping[str, Any],
    *,
    timeout: int,
    task_root: Path | None = None,
    env_type: str = "docker",
) -> AgentResult:
    """在 Harbor 强隔离沙箱中执行单道 DeepSeek Harness 解题任务并回收产物。"""
    workspace = Path(request["workspace"]).resolve()
    trace_dir = Path(request["trace_dir"]).resolve()
    trace_dir.mkdir(parents=True, exist_ok=True)
    effective_timeout = int(timeout or request.get("timeout_seconds") or 1800)
    resolved_task_root = task_root or (Path(request["task_root"]).resolve() if request.get("task_root") else None)
    resolved_env_type = str(request.get("harbor_env") or env_type or "docker").strip()
    base_url = str(request.get("base_url") or os.environ.get("DEEPSEEK_BASE_URL") or "").strip()
    upstream_proxy = request.get("upstream_proxy") or os.environ.get("HEP_SANDBOX_UPSTREAM_PROXY")
    allowed_hosts = resolve_allowed_hosts(base_url, upstream_proxy=upstream_proxy)

    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="hep-harbor-run-") as tmp_root:
        tmp_path = Path(tmp_root)
        task_dir = tmp_path / "task_pkg"
        if resolved_task_root is not None and (resolved_task_root / "task_info.json").is_file():
            export_harbor_task(
                resolved_task_root,
                task_dir,
                task_name=resolved_task_root.parent.name,
                allowed_hosts=allowed_hosts,
                timeout_sec=effective_timeout,
                solver_policy=str(request.get("prompt") or "") if not resolved_task_root else None,
            )
            # 覆盖为本次请求中的精确 prompt（包含 SOLVER_POLICY 等调用方上下文）。
            if request.get("prompt"):
                (task_dir / "instruction.md").write_text(str(request["prompt"]), encoding="utf-8")
        else:
            _export_public_only_harbor_task(
                workspace,
                task_dir,
                prompt=str(request.get("prompt") or ""),
                allowed_hosts=allowed_hosts,
                timeout=effective_timeout,
            )

        jobs_dir = tmp_path / "jobs"
        job_name = f"hep-{uuid.uuid4().hex[:10]}"
        agent_cfg = _build_harbor_agent_config(request, timeout=effective_timeout)
        env_cfg = HarborTrialEnvironmentConfig(
            type=EnvironmentType(resolved_env_type),
            delete=True,
        )
        job_config = JobConfig(
            job_name=job_name,
            jobs_dir=jobs_dir,
            n_concurrent_trials=1,
            skip_credential_checks=True,
            quiet=True,
            environment=env_cfg,
            agents=[agent_cfg],
            tasks=[HarborTrialTaskConfig(path=task_dir)],
        )

        job_result = asyncio.run(_execute_harbor_job(job_config))
        duration = time.monotonic() - started
        trial_uri = None
        trial_exception = None
        if getattr(job_result, "trial_results", None):
            first_trial = job_result.trial_results[0]
            trial_uri = getattr(first_trial, "trial_uri", None)
            trial_exception = getattr(first_trial, "exception_info", None)
        trial_dir = _locate_trial_dir(jobs_dir / job_name, trial_uri=trial_uri)
        result_payload = collect_harbor_trial_outputs(
            trial_dir=trial_dir,
            workspace=workspace,
            trace_dir=trace_dir,
        )

    status = str(result_payload.get("status") or "").strip()
    if trial_exception is not None and status != "completed":
        exc_type = getattr(trial_exception, "exception_type", type(trial_exception).__name__)
        exc_msg = getattr(trial_exception, "exception_message", str(trial_exception))
        if "Timeout" in str(exc_type):
            return AgentResult(
                status="timeout",
                workspace=workspace,
                duration_s=duration,
                message=f"Harbor Solver timed out after {effective_timeout}s: {exc_msg}",
                meta={"result": result_payload, "harbor_exception": str(exc_msg)},
            )
        return AgentResult(
            status="failed",
            returncode=1,
            workspace=workspace,
            duration_s=duration,
            message=f"Harbor Trial failed ({exc_type}): {exc_msg}"[:2000],
            meta={"result": result_payload, "harbor_exception": str(exc_msg)},
        )

    if status != "completed":
        return AgentResult(
            status="failed",
            returncode=int(result_payload.get("return_code") or 1),
            workspace=workspace,
            duration_s=duration,
            message=str(result_payload.get("message") or "Harbor Solver failed")[-2000:],
            meta={"result": result_payload},
        )

    return AgentResult(
        status="ok",
        returncode=0,
        workspace=workspace,
        duration_s=duration,
        message=str(result_payload.get("final_message") or "ok"),
        meta={"result": result_payload},
    )


def run_harbor_batch(
    tasks: list[tuple[str, Path]],
    *,
    output_root: Path,
    model: str,
    timeout: int,
    workers: int = 2,
    env_type: str = "docker",
    provider: str | None = None,
    base_url: str | None = None,
    api: str | None = None,
    api_key_env: str | None = None,
    reasoning_effort: str | None = None,
    context_window: int | None = None,
    input_modalities: list[str] | None = None,
    upstream_proxy: str | None = None,
) -> dict[str, dict[str, Any]]:
    """使用 Harbor 原生并发调度（`n_concurrent_trials`）批量运行一组已审校 HEP 题包。"""
    if not tasks:
        return {}
    output_root = output_root.resolve()
    effective_base_url = (base_url or os.environ.get("DEEPSEEK_BASE_URL") or "").strip()
    effective_proxy = upstream_proxy if upstream_proxy is not None else os.environ.get("HEP_SANDBOX_UPSTREAM_PROXY")
    allowed_hosts = resolve_allowed_hosts(effective_base_url, upstream_proxy=effective_proxy)

    request_template: dict[str, Any] = {
        "model": model,
        "provider": provider or os.environ.get("DEEPSEEK_PROVIDER") or "deepseek-official",
        "base_url": effective_base_url,
        "api": api or os.environ.get("DEEPSEEK_API_PROTOCOL") or "",
        "api_key_env": api_key_env or os.environ.get("DEEPSEEK_API_KEY_ENV") or "DEEPSEEK_API_KEY",
        "reasoning_effort": reasoning_effort or os.environ.get("REASONING_EFFORT") or "",
        "input_modalities": input_modalities or json.loads(os.environ.get("DEEPSEEK_MODEL_INPUT", '["text"]')),
        "enable_root_mcp": True,
        "permission_mode": "danger-full-access",
        "upstream_proxy": effective_proxy,
    }
    if context_window is not None:
        request_template["context_window"] = context_window
    elif os.environ.get("DEEPSEEK_CONTEXT_WINDOW", "").strip():
        request_template["context_window"] = int(os.environ["DEEPSEEK_CONTEXT_WINDOW"].strip())

    harbor_to_ws: dict[str, tuple[str, Path]] = {}
    with tempfile.TemporaryDirectory(prefix="hep-harbor-batch-") as tmp_root:
        tmp_path = Path(tmp_root)
        task_configs: list[HarborTrialTaskConfig] = []
        for ws_name, task_root in tasks:
            exported_dir = export_harbor_task(
                task_root,
                tmp_path / "tasks" / ws_name,
                task_name=ws_name,
                allowed_hosts=allowed_hosts,
                timeout_sec=timeout,
            )
            harbor_to_ws[ws_name] = (ws_name, task_root)
            harbor_to_ws[sanitize_harbor_task_name(ws_name)] = (ws_name, task_root)
            task_configs.append(HarborTrialTaskConfig(path=exported_dir))

        jobs_dir = tmp_path / "jobs"
        job_name = f"hep-batch-{uuid.uuid4().hex[:10]}"
        job_config = JobConfig(
            job_name=job_name,
            jobs_dir=jobs_dir,
            n_concurrent_trials=max(1, int(workers)),
            skip_credential_checks=True,
            quiet=False,
            environment=HarborTrialEnvironmentConfig(
                type=EnvironmentType(env_type),
                delete=True,
            ),
            agents=[_build_harbor_agent_config(request_template, timeout=timeout)],
            tasks=task_configs,
        )
        job_result = asyncio.run(_execute_harbor_job(job_config))

        collected: dict[str, dict[str, Any]] = {}
        for trial in getattr(job_result, "trial_results", []):
            raw_task_name = str(getattr(trial, "task_name", "") or "")
            matched = harbor_to_ws.get(raw_task_name)
            if matched is None:
                # 兜底按目录名后缀匹配
                for ws_name, task_root in tasks:
                    if raw_task_name in {ws_name, sanitize_harbor_task_name(ws_name).split("/")[-1]}:
                        matched = (ws_name, task_root)
                        break
            if matched is None:
                continue
            ws_name, _task_root = matched
            trial_dir = _locate_trial_dir(jobs_dir / job_name, trial_uri=getattr(trial, "trial_uri", None))
            solver_ws = output_root / "solver" / ws_name / "attempts" / uuid.uuid4().hex[:12]
            trace_dir = solver_ws / "agent_trace"
            payload = collect_harbor_trial_outputs(
                trial_dir=trial_dir,
                workspace=solver_ws,
                trace_dir=trace_dir,
            )
            collected[ws_name] = {
                "workspace": str(solver_ws),
                "artifacts": str(solver_ws / "solution"),
                "events_path": str(trace_dir / "deepseek_harness_events.jsonl"),
                "result": payload,
                "exception_info": str(getattr(trial, "exception_info", "") or "") or None,
            }
        return collected
