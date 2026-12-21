"""基于 Harbor BaseInstalledAgent 的 DeepSeek Harness 自定义评测代理适配器。

该模块使 Harbor 调度引擎能够直接在预装 CERN ROOT + root-mcp + Node 24 + dsh 0.3.0-rc.4
的隔离容器中执行 `run_task.mjs`，保留完整 `deepseek_harness_events.jsonl` 原始事件流与
`mcp__root__*` 工具调用，并同步产出 Harbor 标准 ATIF 轨迹文件 `trajectory.json`。
"""
from __future__ import annotations

import json
import os
from pathlib import Path, PurePosixPath
import shlex
import tempfile
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from harbor.agents.capabilities import AgentCapabilities
from harbor.agents.installed.base import BaseInstalledAgent, with_prompt_template
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext
from harbor.models.trajectories import (
    Agent as AtifAgent,
    FinalMetrics,
    Observation,
    ObservationResult,
    Step,
    ToolCall,
    Trajectory,
)

from researchfactory.taskgen.tasks.researchclawbench.hep_trace_metrics import compute_tool_call_metrics

CONTAINER_RUNTIME_RUNNER = "/opt/hep-runtime/deepseek-harness/run_task.mjs"
DSH_LOCKED_VERSION = "0.3.0-rc.4"
CONTAINER_AGENT_LOGS_DIR = PurePosixPath("/logs/agent")


def resolve_docker_upstream_proxy(explicit: str | None = None) -> str | None:
    """仅在显式配置 HEP_SANDBOX_UPSTREAM_PROXY 时返回容器可用代理地址，避免自动暴露宿主机回环代理绕过 allowlist。"""
    raw_explicit = (explicit if explicit is not None else os.environ.get("HEP_SANDBOX_UPSTREAM_PROXY", "")).strip()
    if not raw_explicit or raw_explicit.lower() in {"none", "off", "false", "0"}:
        return None
    parsed = urlsplit(raw_explicit if "://" in raw_explicit else f"http://{raw_explicit}")
    if not parsed.hostname:
        return None
    host = "host.docker.internal" if parsed.hostname in {"127.0.0.1", "localhost", "::1"} else parsed.hostname
    scheme = parsed.scheme or "http"
    port = f":{parsed.port}" if parsed.port else ""
    auth = ""
    if parsed.username:
        auth = parsed.username
        if parsed.password:
            auth += f":{parsed.password}"
        auth += "@"
    return urlunsplit((scheme, f"{auth}{host}{port}", parsed.path, parsed.query, parsed.fragment))


def _stringify_tool_result(value: Any, *, max_chars: int = 16000) -> str:
    """把工具返回值标准化为有界文本，用于 ATIF 观察记录。"""
    if value is None:
        return ""
    if isinstance(value, str):
        text = value
    else:
        text = json.dumps(value, ensure_ascii=False)
    if len(text) > max_chars:
        return text[:max_chars] + "...[truncated]"
    return text


def events_to_atif_trajectory(
    events_path: Path,
    *,
    session_id: str | None = None,
    model_name: str | None = None,
    agent_version: str = DSH_LOCKED_VERSION,
    tool_call_metrics: dict[str, Any] | None = None,
) -> Trajectory | None:
    """将 DeepSeek Harness 原始 NDJSON 事件流转换为 Harbor 标准 ATIF Trajectory。"""
    if not events_path.is_file():
        return None

    events: list[dict[str, Any]] = []
    with events_path.open("r", encoding="utf-8") as stream:
        for line in stream:
            raw = line.strip()
            if not raw:
                continue
            try:
                events.append(json.loads(raw))
            except json.JSONDecodeError:
                continue
    if not events:
        return None

    resolved_session_id = session_id or "hep-dsh-session"
    for event in events:
        if event.get("type") == "session" and event.get("sessionId"):
            resolved_session_id = str(event["sessionId"])
            break

    results_by_call_id: dict[str, dict[str, Any]] = {}
    for event in events:
        if event.get("type") == "tool_result" and event.get("callId") is not None:
            results_by_call_id[str(event["callId"])] = event

    steps: list[Step] = []
    step_id = 0
    pending_reasoning: list[str] = []
    pending_text: list[str] = []
    pending_calls: list[dict[str, Any]] = []

    def _flush_agent_step() -> None:
        nonlocal step_id
        if not pending_reasoning and not pending_text and not pending_calls:
            return
        step_id += 1
        tool_calls: list[ToolCall] | None = None
        observation: Observation | None = None
        if pending_calls:
            tool_calls = []
            obs_results: list[ObservationResult] = []
            for call in pending_calls:
                cid = str(call.get("callId") or f"call-{step_id}-{len(tool_calls)}")
                tool_name = str(call.get("tool") or "unknown")
                raw_args = call.get("args")
                arguments = raw_args if isinstance(raw_args, dict) else {"value": raw_args}
                tool_calls.append(
                    ToolCall(
                        tool_call_id=cid,
                        function_name=tool_name,
                        arguments=arguments,
                    )
                )
                res_event = results_by_call_id.get(cid)
                if res_event is not None:
                    content = _stringify_tool_result(res_event.get("result") or res_event.get("error"))
                    obs_results.append(
                        ObservationResult(
                            source_call_id=cid,
                            content=content,
                            extra={"status": res_event.get("status")},
                        )
                    )
            if obs_results:
                observation = Observation(results=obs_results)

        steps.append(
            Step(
                step_id=step_id,
                source="agent",
                model_name=model_name,
                message="\n".join(pending_text).strip(),
                reasoning_content="\n".join(pending_reasoning).strip() or None,
                tool_calls=tool_calls,
                observation=observation,
            )
        )
        pending_reasoning.clear()
        pending_text.clear()
        pending_calls.clear()

    total_prompt_tokens = 0
    total_completion_tokens = 0
    total_cached_tokens = 0
    has_token_usage = False

    for event in events:
        kind = event.get("type")
        usage = event.get("usage")
        if isinstance(usage, dict):
            inp = usage.get("inputTokens") or usage.get("input_tokens") or usage.get("prompt_tokens") or 0
            out = usage.get("outputTokens") or usage.get("output_tokens") or usage.get("completion_tokens") or 0
            cached = usage.get("cacheReadTokens") or usage.get("cached_tokens") or 0
            if isinstance(inp, (int, float)) and isinstance(out, (int, float)):
                total_prompt_tokens += int(inp)
                total_completion_tokens += int(out)
                total_cached_tokens += int(cached) if isinstance(cached, (int, float)) else 0
                has_token_usage = True

        if kind == "thinking":
            text = str(event.get("text") or "").strip()
            if text:
                pending_reasoning.append(text)
        elif kind == "text":
            text = str(event.get("text") or "").strip()
            if text:
                pending_text.append(text)
        elif kind == "tool_call":
            pending_calls.append(event)
        elif kind == "status" and event.get("phase") in {"step_end", "turn_end"}:
            _flush_agent_step()
        elif kind == "final":
            final_text = str(event.get("text") or "").strip()
            if final_text and (not pending_text or pending_text[-1] != final_text):
                pending_text.append(final_text)
            _flush_agent_step()

    _flush_agent_step()
    if not steps:
        steps.append(Step(step_id=1, source="agent", model_name=model_name, message=""))

    final_metrics = FinalMetrics(
        total_prompt_tokens=total_prompt_tokens if has_token_usage else None,
        total_completion_tokens=total_completion_tokens if has_token_usage else None,
        total_cached_tokens=total_cached_tokens if has_token_usage else None,
        total_steps=len(steps),
        extra={"tool_call_metrics": tool_call_metrics} if tool_call_metrics else None,
    )
    return Trajectory(
        session_id=resolved_session_id,
        agent=AtifAgent(
            name="deepseek_harness",
            version=agent_version,
            model_name=model_name,
        ),
        steps=steps,
        final_metrics=final_metrics,
    )


class DeepSeekHarnessHarborAgent(BaseInstalledAgent):
    """在 Harbor 沙箱容器内运行预装的 DeepSeek Harness (`dsh`) + `root-mcp`。"""

    capabilities = AgentCapabilities(
        base_url=True,
        atif=True,
        reasoning_effort=True,
        mcp_servers=True,
    )

    def __init__(
        self,
        logs_dir: Path,
        model_name: str | None = None,
        *,
        provider: str | None = None,
        api: str | None = None,
        dsh_base_url: str | None = None,
        api_key_env: str | None = None,
        reasoning_effort: str | None = None,
        context_window: int | None = None,
        input_modalities: list[str] | None = None,
        max_turns: int = 120,
        timeout_seconds: int = 1800,
        enable_root_mcp: bool = True,
        permission_mode: str = "danger-full-access",
        upstream_proxy: str | None = None,
        target_id: str = "public-hep-task",
        task_type: str = "hep_solver",
        runtime_profile: str = "hep-rcb",
        **kwargs: Any,
    ) -> None:
        super().__init__(logs_dir=logs_dir, model_name=model_name, **kwargs)
        self._dsh_base_url = (dsh_base_url or self._base_url or "").strip()
        self._provider = (provider or os.environ.get("DEEPSEEK_PROVIDER") or "deepseek-official").strip()
        self._api = (
            api
            if api is not None
            else (
                os.environ.get("DEEPSEEK_API_PROTOCOL")
                or ("anthropic-messages" if self._dsh_base_url and self._provider != "deepseek-official" else "")
            )
        )
        self._api_key_env = (
            api_key_env
            or self._model_api_key_name
            or os.environ.get("DEEPSEEK_API_KEY_ENV")
            or "DEEPSEEK_API_KEY"
        ).strip()
        self._reasoning_effort = (reasoning_effort if reasoning_effort is not None else os.environ.get("REASONING_EFFORT", "")).strip()
        raw_cw = context_window if context_window is not None else os.environ.get("DEEPSEEK_CONTEXT_WINDOW", "").strip()
        self._context_window = int(raw_cw) if raw_cw not in (None, "") else None
        self._input_modalities = list(input_modalities) if input_modalities else json.loads(
            os.environ.get("DEEPSEEK_MODEL_INPUT", '["text"]')
        )
        self._max_turns = int(max_turns)
        self._timeout_seconds = int(timeout_seconds)
        self._enable_root_mcp = bool(enable_root_mcp)
        self._permission_mode = str(permission_mode or "danger-full-access")
        self._upstream_proxy = upstream_proxy
        self._target_id = str(target_id)
        self._task_type = str(task_type)
        self._runtime_profile = str(runtime_profile)

    @staticmethod
    def name() -> str:
        return "deepseek_harness"

    def version(self) -> str | None:
        return DSH_LOCKED_VERSION

    def _effective_model(self) -> str:
        """返回透传给 DeepSeek Harness 的真实模型名。"""
        model = (self.model_name or os.environ.get("DEEPSEEK_MODEL") or "").strip()
        if not model:
            raise ValueError("DeepSeekHarnessHarborAgent 缺少 model_name（或环境变量 DEEPSEEK_MODEL）")
        return model

    def _effective_base_url(self) -> str:
        """解析模型推理端点 URL。"""
        return (self._dsh_base_url or self._base_url or os.environ.get("DEEPSEEK_BASE_URL") or "").strip()

    def build_container_request(self, instruction: str) -> dict[str, Any]:
        """构造容器内 run_task.mjs 使用的请求 JSON（严禁写入任何真实 API Key）。"""
        model = self._effective_model()
        base_url = self._effective_base_url()
        payload: dict[str, Any] = {
            "schema_version": "researchfactory.deepseek_harness_request.v1",
            "target_id": self._target_id,
            "task_type": self._task_type,
            "provider": self._provider,
            "model": model,
            "input_modalities": list(self._input_modalities),
            "api": self._api,
            "base_url": base_url,
            "api_key_env": self._api_key_env,
            "reasoning_effort": self._reasoning_effort,
            "prompt": instruction,
            "system_prompt": "",
            "workspace": "/workspace",
            "trace_dir": str(CONTAINER_AGENT_LOGS_DIR),
            "max_turns": self._max_turns,
            "timeout_seconds": self._timeout_seconds,
            "runtime_profile": self._runtime_profile,
            "sandbox": "harbor",
            "research_services": False,
            "delegate_task_series": False,
            "enable_root_mcp": self._enable_root_mcp,
            "permission_mode": self._permission_mode,
            "harness_home": "/tmp/dsh-home",
            "metadata": {
                "target": {"target_id": self._target_id},
                "skill_name": None,
            },
        }
        if self._context_window is not None:
            payload["context_window"] = self._context_window
        return payload

    def build_exec_env(self) -> dict[str, str]:
        """构造容器内运行命令的环境变量，安全传递推理凭据与代理策略。"""
        api_key = os.environ.get(self._api_key_env, "").strip()
        if not api_key:
            raise RuntimeError(
                f"缺少推理密钥环境变量 {self._api_key_env}，无法在 Harbor 沙箱中调用模型 {self._effective_model()}。"
            )
        exec_env: dict[str, str] = {
            self._api_key_env: api_key,
            "DEEPSEEK_MODEL": self._effective_model(),
            "NO_PROXY": "localhost,127.0.0.1,::1",
            "no_proxy": "localhost,127.0.0.1,::1",
        }
        upstream = resolve_docker_upstream_proxy(self._upstream_proxy)
        if upstream:
            exec_env.update(
                {
                    "HTTP_PROXY": upstream,
                    "HTTPS_PROXY": upstream,
                    "http_proxy": upstream,
                    "https_proxy": upstream,
                    "NODE_USE_ENV_PROXY": "1",
                }
            )
        else:
            exec_env.update(
                {
                    "HTTP_PROXY": "",
                    "HTTPS_PROXY": "",
                    "ALL_PROXY": "",
                    "http_proxy": "",
                    "https_proxy": "",
                    "all_proxy": "",
                    "NODE_USE_ENV_PROXY": "0",
                }
            )
        return exec_env

    async def install(self, environment: BaseEnvironment) -> None:
        """检查镜像内预装的 Node、dsh、root-mcp 与 PyROOT 运行时就绪（零在线安装）。"""
        check_cmd = (
            f"test -f {shlex.quote(CONTAINER_RUNTIME_RUNNER)} && "
            "node --version && "
            "root-mcp --help >/dev/null && "
            "python3 -c 'import ROOT; print(ROOT.gROOT.GetVersion())'"
        )
        await self.exec_as_agent(environment, command=check_cmd)

    def convert_trajectory(self, logs_dir: Path) -> Trajectory | None:
        """从下载到本地的原始事件流生成 ATIF Trajectory。"""
        events_path = logs_dir / "deepseek_harness_events.jsonl"
        if not events_path.is_file():
            return None
        tool_metrics = compute_tool_call_metrics(events_path)
        return events_to_atif_trajectory(
            events_path,
            session_id=self.session_id,
            model_name=self.model_name,
            agent_version=self.version() or DSH_LOCKED_VERSION,
            tool_call_metrics=tool_metrics,
        )

    def _populate_context_from_logs(self, context: AgentContext) -> None:
        """解析原始事件流与结果文件，回填 Harbor AgentContext 并写出 ATIF trajectory.json。"""
        events_path = self.logs_dir / "deepseek_harness_events.jsonl"
        result_path = self.logs_dir / "deepseek_harness_result.json"
        metadata: dict[str, Any] = dict(context.metadata or {})
        metadata["dsh_version"] = DSH_LOCKED_VERSION
        metadata["provider"] = self._provider
        metadata["enable_root_mcp"] = self._enable_root_mcp

        if result_path.is_file():
            try:
                result_data = json.loads(result_path.read_text(encoding="utf-8"))
                metadata["dsh_status"] = result_data.get("status")
                metadata["event_count"] = result_data.get("event_count")
                metadata["final_reason"] = result_data.get("final_reason")
            except (OSError, json.JSONDecodeError):
                pass

        if events_path.is_file():
            tool_metrics = compute_tool_call_metrics(events_path)
            metadata["tool_call_metrics"] = tool_metrics
            trajectory = events_to_atif_trajectory(
                events_path,
                session_id=self.session_id,
                model_name=self.model_name,
                agent_version=DSH_LOCKED_VERSION,
                tool_call_metrics=tool_metrics,
            )
            if trajectory is not None:
                (self.logs_dir / "trajectory.json").write_text(
                    trajectory.model_dump_json(indent=2) + "\n",
                    encoding="utf-8",
                )
                if trajectory.final_metrics is not None:
                    if trajectory.final_metrics.total_prompt_tokens is not None:
                        context.n_input_tokens = trajectory.final_metrics.total_prompt_tokens
                    if trajectory.final_metrics.total_completion_tokens is not None:
                        context.n_output_tokens = trajectory.final_metrics.total_completion_tokens
                    if trajectory.final_metrics.total_cached_tokens is not None:
                        context.n_cache_tokens = trajectory.final_metrics.total_cached_tokens

        context.metadata = metadata

    @with_prompt_template
    async def run(
        self,
        instruction: str,
        environment: BaseEnvironment,
        context: AgentContext,
    ) -> None:
        """在 Harbor 容器内运行 DeepSeek Harness 并在退出后同步回填日志与轨迹。"""
        request_payload = self.build_container_request(instruction)
        exec_env = self.build_exec_env()
        remote_request = f"{CONTAINER_AGENT_LOGS_DIR}/deepseek_harness_request.json"

        await self.exec_as_agent(
            environment,
            command=f"mkdir -p {shlex.quote(str(CONTAINER_AGENT_LOGS_DIR))} /workspace/solution /tmp/dsh-home",
        )
        with tempfile.TemporaryDirectory(prefix="hep-harbor-req-") as tmp_dir:
            local_req = Path(tmp_dir) / "deepseek_harness_request.json"
            local_req.write_text(
                json.dumps(request_payload, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            await environment.upload_file(local_req, remote_request)

        # 无论 run_task.mjs 是否非零退出，都将结果文件迁入 /logs/agent 便于宿主机回收诊断。
        run_cmd = (
            "set +e; "
            f"node {shlex.quote(CONTAINER_RUNTIME_RUNNER)} --request {shlex.quote(remote_request)}; "
            "rc=$?; "
            "if [ -f /workspace/deepseek_harness_result.json ]; then "
            f"cp /workspace/deepseek_harness_result.json {shlex.quote(str(CONTAINER_AGENT_LOGS_DIR))}/deepseek_harness_result.json && "
            "rm -f /workspace/deepseek_harness_result.json; "
            "fi; "
            "exit $rc"
        )
        try:
            await self.exec_as_agent(
                environment,
                command=run_cmd,
                env=exec_env,
                cwd="/workspace",
                timeout_sec=self._timeout_seconds,
            )
        finally:
            if not environment.is_path_mounted(CONTAINER_AGENT_LOGS_DIR, self.logs_dir):
                try:
                    await environment.download_dir(
                        source_dir=str(CONTAINER_AGENT_LOGS_DIR),
                        target_dir=self.logs_dir,
                    )
                except Exception:
                    pass
            self._populate_context_from_logs(context)
