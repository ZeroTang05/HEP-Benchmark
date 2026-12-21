"""OpenSandbox 强隔离 Solver 运行时的配置、网络白名单与凭据保险箱契约测试。"""
from __future__ import annotations

from pathlib import Path

import pytest

from researchfactory.taskgen.agents.hep_opensandbox import (
    build_network_and_vault_spec,
    parse_llm_endpoint,
    render_opensandbox_toml,
    resolve_docker_upstream_proxy,
)


def test_parse_llm_endpoint_handles_custom_and_default_providers() -> None:
    assert parse_llm_endpoint("deepseek-official", "") == ("https", "api.deepseek.com", 443)
    assert parse_llm_endpoint("minimax", "https://api.minimaxi.com/anthropic") == (
        "https",
        "api.minimaxi.com",
        443,
    )
    assert parse_llm_endpoint("local-vllm", "http://10.0.0.8:8000/v1") == (
        "http",
        "10.0.0.8",
        8000,
    )
    with pytest.raises(ValueError):
        parse_llm_endpoint("custom-no-url", "")


def test_build_network_and_vault_spec_enforces_default_deny_and_protocol_headers() -> None:
    policy_oai, creds_oai, bindings_oai = build_network_and_vault_spec(
        provider="hep-sage",
        api_protocol="openai-completions",
        base_url="https://discovery-api.intern-ai.org.cn/v1",
        real_api_key="sk-secret-value",
    )
    assert policy_oai.default_action == "deny"
    assert len(policy_oai.egress) == 1
    assert policy_oai.egress[0].action == "allow"
    assert policy_oai.egress[0].target == "discovery-api.intern-ai.org.cn"
    assert policy_oai.egress[0].ports is None
    assert len(creds_oai) == 1
    assert [b.name for b in bindings_oai] == ["llm-bearer"]

    policy_ip, _creds_ip, _bindings_ip = build_network_and_vault_spec(
        provider="local-vllm",
        api_protocol="openai-completions",
        base_url="http://10.0.0.8:8000/v1",
        real_api_key="sk-local",
    )
    assert policy_ip.egress[0].target == "10.0.0.8"
    assert policy_ip.egress[0].ports == [8000]

    policy_anth, creds_anth, bindings_anth = build_network_and_vault_spec(
        provider="minimax",
        api_protocol="anthropic-messages",
        base_url="https://api.minimaxi.com/anthropic",
        real_api_key="sk-cp-secret",
    )
    assert policy_anth.default_action == "deny"
    assert policy_anth.egress[0].target == "api.minimaxi.com"
    assert len(creds_anth) == 2
    assert [b.name for b in bindings_anth] == ["llm-anthropic-headers"]
    assert bindings_anth[0].auth.type == "customHeaders"


def test_resolve_docker_upstream_proxy_maps_loopback_to_host_docker_internal(monkeypatch) -> None:
    monkeypatch.setenv("HEP_SANDBOX_UPSTREAM_PROXY", "http://127.0.0.1:17907")
    assert resolve_docker_upstream_proxy() == "http://host.docker.internal:17907"

    monkeypatch.setenv("HEP_SANDBOX_UPSTREAM_PROXY", "none")
    assert resolve_docker_upstream_proxy() is None


def test_render_opensandbox_toml_enables_dns_nft_and_allowed_host_paths(tmp_path: Path) -> None:
    toml_text = render_opensandbox_toml(
        host="127.0.0.1",
        port=18890,
        api_key="test-token",
        sqlite_path=tmp_path / "opensandbox.db",
        allowed_host_paths=["/Users/tang/Developer/research/HEP", "/tmp"],
        upstream_proxy="http://host.docker.internal:17907",
    )
    assert 'resolve_internal = false' in toml_text
    assert 'mode = "dns+nft"' in toml_text
    assert 'publish_host = "127.0.0.1"' in toml_text
    assert '"/Users/tang/Developer/research/HEP"' in toml_text
    assert 'url = "http://host.docker.internal:17907"' in toml_text
