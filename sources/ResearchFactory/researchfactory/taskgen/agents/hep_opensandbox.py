"""基于 OpenSandbox (opensandbox-group/OpenSandbox) 的强隔离 Solver 执行运行时。

该模块直接调用官方 `opensandbox` Python SDK 与 `opensandbox-server` 控制面，在 Docker
沙箱容器中运行 DeepSeek Harness (`dsh`) + `root-mcp`：
1. 文件系统隔离：仅将公开输入 `task/` 以只读卷 (`read_only=True`) 挂载至 `/workspace/task`，
   写入只读 `/workspace/output_contract.json`，并将 `/workspace/solution` 与 `/workspace_trace`
   挂载为独立输出卷；宿主机的 `target_study/`、`.cache/`、`.env` 完全不可见。
2. 网络防作弊隔离：开启 `NetworkPolicy(default_action="deny")`，阻断一切外部互联网访问，
   仅在 `egress` 白名单中放行当前大模型 API 域名与端口。
3. 凭据零暴露：启用 `CredentialProxyConfig(enabled=True)` 与宿主机侧 `Credential Vault`
   (Egress Sidecar)，在 HTTPS 流量出境时动态注入真实 `Authorization` / `x-api-key` 请求头，
   沙箱容器内环境变量、进程与日志全程只包含占位符。
"""
from __future__ import annotations

import atexit
from datetime import timedelta
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Mapping
from urllib.parse import urlsplit, urlunsplit
from urllib.request import getproxies

import httpx
from opensandbox import SandboxSync
from opensandbox.config import ConnectionConfigSync
from opensandbox.models.execd import RunCommandOpts
from opensandbox.models.filesystem import WriteEntry
from opensandbox.models.sandboxes import (
    Credential,
    CredentialBinding,
    CredentialProxyConfig,
    Host,
    NetworkPolicy,
    NetworkRule,
    Volume,
)

from researchfactory.taskgen.core.types import AgentResult

DEFAULT_SANDBOX_IMAGE = "hep-root-sandbox:latest"
DEFAULT_EXECD_IMAGE = "sandbox-registry.cn-zhangjiakou.cr.aliyuncs.com/opensandbox/execd:v1.1.0"
DEFAULT_EGRESS_IMAGE = "sandbox-registry.cn-zhangjiakou.cr.aliyuncs.com/opensandbox/egress:v1.1.7"
DEFAULT_SERVER_HOST = "127.0.0.1"
DEFAULT_SERVER_PORT = 18890
PLACEHOLDER_KEY_ENV = "RESEARCHFACTORY_SANDBOX_PLACEHOLDER_KEY"
PLACEHOLDER_KEY_VALUE = "OPENSANDBOX_CREDENTIAL_VAULT_MANAGED"
CONTAINER_RUNTIME_RUNNER = "/opt/hep-runtime/deepseek-harness/run_task.mjs"

_SERVER_LOCK = threading.Lock()
_MANAGED_SERVER_PROC: subprocess.Popen[str] | None = None
_MANAGED_SERVER_DOMAIN: str | None = None
_MANAGED_SERVER_API_KEY: str | None = None
_MANAGED_ALLOWED_PREFIXES: tuple[str, ...] = ()


def _project_root() -> Path:
    """定位 HEP 项目根目录。"""
    bundle_root = os.environ.get("RESEARCHFACTORY_BUNDLE_ROOT", "").strip()
    if bundle_root:
        return Path(bundle_root).expanduser().resolve()
    return Path(__file__).resolve().parents[5]


def _opensandbox_server_binary() -> str:
    """定位当前虚拟环境中的 opensandbox-server 可执行文件。"""
    configured = os.environ.get("HEP_OPENSANDBOX_SERVER_BIN", "").strip()
    if configured:
        return configured
    for bin_dir in (Path(sys.executable).parent, Path(sys.prefix) / "bin", _project_root() / ".venv/bin"):
        candidate = bin_dir / "opensandbox-server"
        if candidate.is_file():
            return str(candidate)
    found = shutil.which("opensandbox-server")
    if found:
        return found
    raise FileNotFoundError("未找到 opensandbox-server 可执行文件，请先执行 uv sync 安装依赖。")


def _ensure_no_proxy_for_loopback() -> None:
    """确保本地回环地址不经过系统 HTTP 代理，避免 SDK 访问本地控制面与 execd 端口失败。"""
    required = ("localhost", "127.0.0.1", "::1")
    for env_key in ("NO_PROXY", "no_proxy"):
        existing = [item.strip() for item in os.environ.get(env_key, "").split(",") if item.strip()]
        for host in required:
            if host not in existing:
                existing.append(host)
        os.environ[env_key] = ",".join(existing)


def resolve_docker_upstream_proxy() -> str | None:
    """解析宿主机 HTTP(S) 代理并转换为 Docker Egress Sidecar 可达的上游代理地址。"""
    explicit = os.environ.get("HEP_SANDBOX_UPSTREAM_PROXY", "").strip()
    if explicit.lower() in {"none", "off", "false", "0"}:
        return None
    raw_proxy = (
        explicit
        or os.environ.get("HTTPS_PROXY", "").strip()
        or os.environ.get("https_proxy", "").strip()
        or os.environ.get("HTTP_PROXY", "").strip()
        or os.environ.get("http_proxy", "").strip()
    )
    if not raw_proxy:
        sys_proxies = getproxies()
        raw_proxy = str(sys_proxies.get("https") or sys_proxies.get("http") or "").strip()
    if not raw_proxy:
        return None
    parsed = urlsplit(raw_proxy if "://" in raw_proxy else f"http://{raw_proxy}")
    if not parsed.hostname:
        raise ValueError(f"无法解析宿主机代理地址：{raw_proxy!r}")
    host = parsed.hostname
    if host in {"127.0.0.1", "localhost", "::1"}:
        host = "host.docker.internal"
    netloc = f"{host}:{parsed.port}" if parsed.port else host
    if parsed.username:
        userinfo = f"{parsed.username}:{parsed.password}" if parsed.password else parsed.username
        netloc = f"{userinfo}@{netloc}"
    return urlunsplit((parsed.scheme or "http", netloc, parsed.path or "", "", ""))


def parse_llm_endpoint(provider: str, base_url: str) -> tuple[str, str, int]:
    """解析大模型接口的 (scheme, hostname, port)，非法地址立即 fast-fail。"""
    effective = base_url.strip() or ("https://api.deepseek.com" if provider == "deepseek-official" else "")
    if not effective:
        raise ValueError(f"自定义 provider {provider!r} 缺少 base_url，无法构建沙箱出口白名单。")
    parsed = urlsplit(effective)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError(f"无效的大模型 base_url：{effective!r}")
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    return parsed.scheme, parsed.hostname, port


def build_network_and_vault_spec(
    *,
    provider: str,
    api_protocol: str,
    base_url: str,
    real_api_key: str,
) -> tuple[NetworkPolicy, list[Credential], list[CredentialBinding]]:
    """构造默认断网白名单策略与 Credential Vault 认证头绑定配置。"""
    if not real_api_key.strip():
        raise ValueError("真实大模型 API Key 不能为空。")
    scheme, host, port = parse_llm_endpoint(provider, base_url)
    try:
        ipaddress.ip_address(host)
        is_ip_target = True
    except ValueError:
        is_ip_target = False
    egress_rule = (
        NetworkRule(action="allow", target=host, ports=[port])
        if is_ip_target
        else NetworkRule(action="allow", target=host)
    )
    network_policy = NetworkPolicy(
        default_action="deny",
        egress=[egress_rule],
    )
    token = real_api_key.strip()
    match_spec: dict[str, Any] = {"schemes": [scheme], "hosts": [host]}
    if (scheme == "https" and port != 443) or (scheme == "http" and port != 80):
        match_spec["ports"] = [port]

    if api_protocol == "anthropic-messages":
        # 单条 customHeaders 绑定同时注入 x-api-key 与 Authorization，避免同域名多绑定冲突。
        credentials = [
            Credential(name="llm-api-key", source={"value": token}),
            Credential(name="llm-bearer-header", source={"value": f"Bearer {token}"}),
        ]
        bindings = [
            CredentialBinding(
                name="llm-anthropic-headers",
                match=match_spec,
                auth={
                    "type": "customHeaders",
                    "headers": [
                        {"name": "x-api-key", "credential": "llm-api-key"},
                        {"name": "Authorization", "credential": "llm-bearer-header"},
                    ],
                },
            )
        ]
    else:
        credentials = [Credential(name="llm-api-key", source={"value": token})]
        bindings = [
            CredentialBinding(
                name="llm-bearer",
                match=match_spec,
                auth={"type": "bearer", "credential": "llm-api-key"},
            )
        ]
    return network_policy, credentials, bindings


def render_opensandbox_toml(
    *,
    host: str,
    port: int,
    api_key: str,
    sqlite_path: Path,
    allowed_host_paths: list[str],
    upstream_proxy: str | None,
    execd_image: str = DEFAULT_EXECD_IMAGE,
    egress_image: str = DEFAULT_EGRESS_IMAGE,
) -> str:
    """生成 OpenSandbox 本地 Docker 控制面 TOML 配置（启用 dns+nft 与 Credential Vault 边车）。"""
    paths_literal = json.dumps(sorted(set(allowed_host_paths)))
    lines = [
        "[server]",
        f'host = {json.dumps(host)}',
        f"port = {port}",
        "max_sandbox_timeout_seconds = 86400",
        f'api_key = {json.dumps(api_key)}',
        "",
        "[proxy]",
        "resolve_internal = false",
        "",
        "[log]",
        'level = "INFO"',
        "",
        "[runtime]",
        'type = "docker"',
        f'execd_image = {json.dumps(execd_image)}',
        "",
        "[storage]",
        f"allowed_host_paths = {paths_literal}",
        'volume_default_size = "1Gi"',
        "",
        "[store]",
        'type = "sqlite"',
        f'path = {json.dumps(str(sqlite_path))}',
        "",
        "[docker]",
        'network_mode = "bridge"',
        'publish_host = "127.0.0.1"',
        "port_range_min = 41000",
        "port_range_max = 59000",
        'drop_capabilities = ["AUDIT_WRITE", "MKNOD", "NET_ADMIN", "NET_RAW", "SYS_ADMIN", "SYS_MODULE", "SYS_PTRACE", "SYS_TIME", "SYS_TTY_CONFIG"]',
        "no_new_privileges = true",
        "pids_limit = 2048",
        "",
        "[ingress]",
        'mode = "direct"',
        "",
        "[egress]",
        f'image = {json.dumps(egress_image)}',
        'mode = "dns+nft"',
        "readiness_timeout_seconds = 45.0",
    ]
    if upstream_proxy:
        lines.extend([
            "",
            "[egress.upstream_proxy]",
            f'url = {json.dumps(upstream_proxy)}',
        ])
    return "\n".join(lines) + "\n"


def _is_server_healthy(domain: str, api_key: str | None = None) -> bool:
    """直连检查本地 OpenSandbox Server 健康状态。"""
    headers = {"OPEN-SANDBOX-API-KEY": api_key} if api_key else {}
    try:
        with httpx.Client(trust_env=False, timeout=2.0) as client:
            resp = client.get(f"http://{domain}/health", headers=headers)
            return resp.status_code == 200
    except httpx.HTTPError:
        return False


def _pick_free_port(preferred: int = DEFAULT_SERVER_PORT) -> int:
    """优先使用默认端口，被占用时分配空闲本地端口。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((DEFAULT_SERVER_HOST, preferred))
            return preferred
        except OSError:
            sock.bind((DEFAULT_SERVER_HOST, 0))
            return int(sock.getsockname()[1])


def shutdown_opensandbox_server() -> None:
    """终止并清理本进程自动拉起的 opensandbox-server 后台守护进程。"""
    global _MANAGED_SERVER_PROC, _MANAGED_SERVER_DOMAIN, _MANAGED_SERVER_API_KEY, _MANAGED_ALLOWED_PREFIXES
    with _SERVER_LOCK:
        proc = _MANAGED_SERVER_PROC
        _MANAGED_SERVER_PROC = None
        _MANAGED_SERVER_DOMAIN = None
        _MANAGED_SERVER_API_KEY = None
        _MANAGED_ALLOWED_PREFIXES = ()
        if proc is None:
            return
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=3)


atexit.register(shutdown_opensandbox_server)


def ensure_opensandbox_server(workspace: Path) -> ConnectionConfigSync:
    """确保 OpenSandbox 控制面服务就绪并返回同步连接配置。"""
    global _MANAGED_SERVER_PROC, _MANAGED_SERVER_DOMAIN, _MANAGED_SERVER_API_KEY, _MANAGED_ALLOWED_PREFIXES
    _ensure_no_proxy_for_loopback()

    external_domain = os.environ.get("HEP_OPENSANDBOX_DOMAIN", "").strip()
    if external_domain:
        ext_key = os.environ.get("OPEN_SANDBOX_API_KEY", "").strip() or None
        if not _is_server_healthy(external_domain, ext_key):
            raise RuntimeError(f"外部 OpenSandbox 服务不可用：http://{external_domain}/health")
        return ConnectionConfigSync(
            domain=external_domain,
            api_key=ext_key,
            request_timeout=timedelta(seconds=60),
            disable_metrics=True,
        )

    needed_prefix = str(workspace.resolve().parent)
    with _SERVER_LOCK:
        if (
            _MANAGED_SERVER_PROC is not None
            and _MANAGED_SERVER_PROC.poll() is None
            and _MANAGED_SERVER_DOMAIN is not None
            and any(
                needed_prefix == prefix or needed_prefix.startswith(prefix.rstrip("/") + "/")
                for prefix in _MANAGED_ALLOWED_PREFIXES
            )
            and _is_server_healthy(_MANAGED_SERVER_DOMAIN, _MANAGED_SERVER_API_KEY)
        ):
            return ConnectionConfigSync(
                domain=_MANAGED_SERVER_DOMAIN,
                api_key=_MANAGED_SERVER_API_KEY,
                request_timeout=timedelta(seconds=60),
                disable_metrics=True,
            )

        # 若旧实例存在但白名单目录不覆盖新工作区，先安全关闭再按合并目录重启。
        if _MANAGED_SERVER_PROC is not None and _MANAGED_SERVER_PROC.poll() is None:
            _MANAGED_SERVER_PROC.terminate()
            try:
                _MANAGED_SERVER_PROC.wait(timeout=5)
            except subprocess.TimeoutExpired:
                _MANAGED_SERVER_PROC.kill()
                _MANAGED_SERVER_PROC.wait(timeout=3)

        project_root = _project_root()
        state_dir = project_root / ".cache/opensandbox"
        state_dir.mkdir(parents=True, exist_ok=True)
        lock_file = (state_dir / "server.lock").open("w", encoding="utf-8")
        try:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            raw_tmp = Path(tempfile.gettempdir())
            allowed_prefixes = sorted({
                *_MANAGED_ALLOWED_PREFIXES,
                str(project_root),
                str(project_root.resolve()),
                str(raw_tmp),
                str(raw_tmp.resolve()),
                str(workspace.parent),
                needed_prefix,
            })
            port = _pick_free_port(DEFAULT_SERVER_PORT)
            domain = f"{DEFAULT_SERVER_HOST}:{port}"
            api_key = secrets.token_urlsafe(24)
            config_path = state_dir / f"sandbox-{port}.toml"
            sqlite_path = state_dir / f"opensandbox-{port}.db"
            log_path = state_dir / f"opensandbox-server-{port}.log"

            toml_text = render_opensandbox_toml(
                host=DEFAULT_SERVER_HOST,
                port=port,
                api_key=api_key,
                sqlite_path=sqlite_path,
                allowed_host_paths=allowed_prefixes,
                upstream_proxy=resolve_docker_upstream_proxy(),
                execd_image=os.environ.get("HEP_OPENSANDBOX_EXECD_IMAGE", DEFAULT_EXECD_IMAGE).strip(),
                egress_image=os.environ.get("HEP_OPENSANDBOX_EGRESS_IMAGE", DEFAULT_EGRESS_IMAGE).strip(),
            )
            config_path.write_text(toml_text, encoding="utf-8")

            server_bin = _opensandbox_server_binary()
            log_handle = log_path.open("w", encoding="utf-8")
            proc = subprocess.Popen(
                [server_bin, "--config", str(config_path)],
                cwd=str(project_root),
                env={**os.environ},
                stdout=log_handle,
                stderr=subprocess.STDOUT,
                text=True,
            )
            deadline = time.monotonic() + 25.0
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    log_tail = log_path.read_text(encoding="utf-8")[-2000:]
                    raise RuntimeError(
                        f"opensandbox-server 启动后异常退出 (code={proc.returncode}):\n{log_tail}"
                    )
                if _is_server_healthy(domain, api_key):
                    _MANAGED_SERVER_PROC = proc
                    _MANAGED_SERVER_DOMAIN = domain
                    _MANAGED_SERVER_API_KEY = api_key
                    _MANAGED_ALLOWED_PREFIXES = tuple(allowed_prefixes)
                    return ConnectionConfigSync(
                        domain=domain,
                        api_key=api_key,
                        request_timeout=timedelta(seconds=60),
                        disable_metrics=True,
                    )
                time.sleep(0.25)

            proc.kill()
            log_tail = log_path.read_text(encoding="utf-8")[-2000:]
            raise TimeoutError(f"等待 opensandbox-server 就绪超时 (25s):\n{log_tail}")
        finally:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            lock_file.close()


def _ensure_docker_image_exists(image: str) -> None:
    """检查目标沙箱镜像是否已构建，缺失时立即 fast-fail 并给出明确构建命令。"""
    proc = subprocess.run(
        ["docker", "image", "inspect", image],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"未找到 Solver 沙箱镜像 {image!r}；请先执行：docker build -t {image} runtime/root-sandbox"
        )


def run_in_opensandbox(request: Mapping[str, Any], *, timeout: int) -> AgentResult:
    """在 OpenSandbox 强隔离 Docker 容器中执行一次 DeepSeek Harness 解题任务。"""
    workspace = Path(str(request["workspace"])).resolve()
    trace_dir = Path(str(request["trace_dir"])).resolve()
    public_task_dir = workspace / "task"
    solution_dir = workspace / "solution"
    contract_path = workspace / "output_contract.json"

    if not public_task_dir.is_dir():
        raise FileNotFoundError(f"Solver 沙箱缺少公开题目目录：{public_task_dir}")
    if not contract_path.is_file():
        raise FileNotFoundError(f"Solver 沙箱缺少输出契约文件：{contract_path}")
    solution_dir.mkdir(parents=True, exist_ok=True)
    trace_dir.mkdir(parents=True, exist_ok=True)

    image = os.environ.get("HEP_ROOT_SANDBOX_IMAGE", DEFAULT_SANDBOX_IMAGE).strip() or DEFAULT_SANDBOX_IMAGE
    _ensure_docker_image_exists(image)

    provider = str(request.get("provider") or "deepseek-official")
    api_protocol = str(request.get("api") or "openai-completions")
    base_url = str(request.get("base_url") or "")
    api_key_env = str(request.get("api_key_env") or "DEEPSEEK_API_KEY")
    real_api_key = os.environ.get(api_key_env, "").strip()
    if not real_api_key:
        raise RuntimeError(f"宿主机环境缺少大模型密钥变量 {api_key_env!r}，无法注入 Credential Vault。")

    network_policy, credentials, bindings = build_network_and_vault_spec(
        provider=provider,
        api_protocol=api_protocol,
        base_url=base_url,
        real_api_key=real_api_key,
    )
    conn_cfg = ensure_opensandbox_server(workspace)

    # 容器侧运行请求：工作区与轨迹映射到容器内挂载路径，API Key 替换为占位变量名。
    container_request = {
        **dict(request),
        "workspace": "/workspace",
        "trace_dir": "/workspace_trace",
        "harness_home": "/tmp/dsh-home",
        "api_key_env": PLACEHOLDER_KEY_ENV,
        "research_services": False,
        "enable_root_mcp": bool(request.get("enable_root_mcp", True)),
        "permission_mode": "danger-full-access",
    }
    sandbox_request_path = trace_dir / "deepseek_harness_request.sandbox.json"
    sandbox_request_path.write_text(
        json.dumps(container_request, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    cpu_limit = os.environ.get("HEP_SOLVER_SANDBOX_CPU", "4").strip() or "4"
    mem_limit = os.environ.get("HEP_SOLVER_SANDBOX_MEMORY", "8Gi").strip() or "8Gi"
    effective_timeout = max(120, int(timeout))

    started = time.monotonic()
    sandbox = SandboxSync.create(
        image,
        connection_config=conn_cfg,
        timeout=timedelta(seconds=effective_timeout + 120),
        ready_timeout=timedelta(seconds=60),
        resource={"cpu": cpu_limit, "memory": mem_limit},
        network_policy=network_policy,
        credential_proxy=CredentialProxyConfig(enabled=True),
        volumes=[
            Volume(
                name="public-task",
                host=Host(path=str(public_task_dir)),
                mount_path="/workspace/task",
                read_only=True,
            ),
            Volume(
                name="solution-out",
                host=Host(path=str(solution_dir)),
                mount_path="/workspace/solution",
                read_only=False,
            ),
            Volume(
                name="agent-trace",
                host=Host(path=str(trace_dir)),
                mount_path="/workspace_trace",
                read_only=False,
            ),
        ],
        metadata={"role": "hep_solver", "target_id": str(request.get("target_id") or "hep")},
    )
    try:
        sandbox.credential_vault.create(credentials=credentials, bindings=bindings)
        sandbox.files.write_files([
            WriteEntry(
                path="/workspace/output_contract.json",
                data=contract_path.read_text(encoding="utf-8"),
                mode=444,
            )
        ])

        execution = sandbox.commands.run(
            f"node {CONTAINER_RUNTIME_RUNNER} --request /workspace_trace/deepseek_harness_request.sandbox.json",
            opts=RunCommandOpts(
                working_directory="/workspace",
                timeout=timedelta(seconds=effective_timeout),
                envs={
                    PLACEHOLDER_KEY_ENV: PLACEHOLDER_KEY_VALUE,
                    "DEEPSEEK_HARNESS_PERMISSION_MODE": "danger-full-access",
                    "DEEPSEEK_HARNESS_APPROVAL_POLICY": "never",
                },
            ),
        )
        duration = time.monotonic() - started

        raw_result_text = ""
        try:
            raw_result_text = sandbox.files.read_file("/workspace/deepseek_harness_result.json")
        except Exception:  # noqa: BLE001 - 容器内桥接在极端崩溃或超时时可能未写出结果文件
            raw_result_text = ""

        if execution.error is not None and execution.error.name == "CommandTimeout":
            return AgentResult(
                status="timeout",
                workspace=workspace,
                duration_s=duration,
                message=f"OpenSandbox Solver timed out after {effective_timeout}s",
                meta={"sandbox_id": sandbox.id, "request_path": str(sandbox_request_path)},
            )

        if not raw_result_text.strip():
            stderr_tail = "\n".join(msg.text for msg in execution.logs.stderr)[-2000:]
            err_detail = f"{execution.error.name}: {execution.error.value}" if execution.error else stderr_tail
            raise RuntimeError(
                f"OpenSandbox Solver 未生成 deepseek_harness_result.json ({err_detail})"
            )

        result = json.loads(raw_result_text)
        # 将容器内轨迹路径映射回宿主机实际轨迹路径，保证下游评分与 Judge 直接读取。
        result["events_path"] = str(trace_dir / "deepseek_harness_events.jsonl")
        result["stderr_path"] = str(trace_dir / "deepseek_harness_stderr.log")
        result["model_patch_path"] = str(trace_dir / "deepseek_harness_model.patch.yml")
        result["sandbox_backend"] = "opensandbox"
        result["sandbox_id"] = sandbox.id

        host_result_path = workspace / "deepseek_harness_result.json"
        host_result_path.write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        status = str(result.get("status") or "").strip()
        exit_code = int(result.get("return_code") or (execution.error.exit_code if execution.error and execution.error.exit_code is not None else 0))
        if execution.error is not None or exit_code != 0 or status != "completed":
            stderr_tail = "\n".join(msg.text for msg in execution.logs.stderr)[-2000:]
            return AgentResult(
                status="failed",
                returncode=exit_code or 1,
                workspace=workspace,
                duration_s=duration,
                message=str(result.get("message") or stderr_tail)[-2000:],
                meta={"sandbox_id": sandbox.id, "request_path": str(sandbox_request_path), "result": result},
            )

        return AgentResult(
            status="ok",
            returncode=0,
            workspace=workspace,
            duration_s=duration,
            message=str(result.get("final_message") or "ok"),
            meta={"sandbox_id": sandbox.id, "request_path": str(sandbox_request_path), "result": result},
        )
    finally:
        sandbox.destroy()
