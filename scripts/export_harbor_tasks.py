"""将已审校通过的 HEP（RCB 格式）题库批量导出为标准 Harbor 评测题包集。"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
sys.path.insert(0, str(PROJECT_ROOT / "sources/ResearchFactory"))

from model_profiles import load_profile  # noqa: E402
from researchfactory.taskgen.tasks.researchclawbench.hep_harbor import (  # noqa: E402
    export_harbor_dataset,
    resolve_allowed_hosts,
)


def main() -> int:
    """命令行入口：导出 reviewed/ 题库至标准 Harbor 题包目录与 dataset.toml。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review-root", type=Path, required=True, help="包含已审校通过任务子目录的 reviewed/ 路径")
    parser.add_argument("--output-root", type=Path, required=True, help="导出的 Harbor 题包输出目录")
    parser.add_argument("--task", action="append", dest="tasks", help="仅导出指定任务目录名（可多次传参）")
    parser.add_argument("--limit", type=int, help="仅导出前 N 道题")
    parser.add_argument("--profile", help="可选：从 config/model_profiles.json 读取推理端点域名加入 allowlist")
    parser.add_argument("--allowed-host", action="append", dest="allowed_hosts", default=[], help="显式追加 allowlist 放行域名")
    parser.add_argument("--timeout", type=float, default=1800.0, help="Agent 单题超时秒数，默认 1800")
    parser.add_argument("--cpus", type=int, help="容器 CPU 核数配额，默认读取 HEP_SOLVER_SANDBOX_CPU 或 4")
    parser.add_argument("--memory-mb", type=int, help="容器内存上限 (MB)，默认读取 HEP_SOLVER_SANDBOX_MEMORY_MB 或 8192")
    parser.add_argument("--base-image", help="覆盖基础镜像，默认 hep-root-sandbox:latest")
    parser.add_argument("--no-mcp-servers", action="store_true", help="不在 task.toml 中写入 [[environment.mcp_servers]]")
    args = parser.parse_args()

    base_url = ""
    if args.profile:
        profile = load_profile(args.profile)
        base_url = str(profile.runtime_env().get("DEEPSEEK_BASE_URL") or "")
    hosts = resolve_allowed_hosts(base_url, extra_hosts=args.allowed_hosts)

    summary = export_harbor_dataset(
        args.review_root,
        args.output_root,
        task_names=args.tasks,
        limit=args.limit,
        allowed_hosts=hosts,
        timeout_sec=args.timeout,
        cpus=args.cpus,
        memory_mb=args.memory_mb,
        base_image=args.base_image,
        enable_mcp_servers=not args.no_mcp_servers,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
