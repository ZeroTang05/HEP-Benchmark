"""选择模型，自动完成论文准备、任务生成、审核、解题、评分和科学评审。"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from model_profiles import PROJECT_ROOT, load_profile, load_tool_env
from researchfactory.recall.paper_assets import DEFAULT_PDF_BACKEND


def positive_int(value: str) -> int:
    """让非法并发数或论文数量在启动模型前报错。"""
    result = int(value)
    if result <= 0:
        raise argparse.ArgumentTypeError("请输入大于零的整数")
    return result


def build_parser() -> argparse.ArgumentParser:
    """定义模型切换与小规模试运行参数。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", help="连接配置；默认使用 local，读取本机 .env")
    parser.add_argument("--model", help="临时覆盖 .env 中的默认模型名（作为未单独指定阶段模型的默认值）")
    parser.add_argument("--build-model", help="覆盖 build 阶段模型名")
    parser.add_argument("--review-model", help="覆盖 review 深审阶段模型名")
    parser.add_argument("--review-effort", help="覆盖 review 深审阶段 reasoning_effort")
    parser.add_argument(
        "--review-triage-model",
        default=os.environ.get("HEP_REVIEW_TRIAGE_MODEL") or None,
        help="启用递进审校：指定第 1 层初筛模型名；留空则直接单阶段深审",
    )
    parser.add_argument(
        "--review-triage-effort",
        default=os.environ.get("HEP_REVIEW_TRIAGE_EFFORT") or None,
        help="递进审校第 1 层初筛 reasoning_effort（如 medium / high）",
    )
    parser.add_argument("--review-triage-timeout", type=positive_int, default=600, help="递进审校第 1 层初筛超时秒数")
    parser.add_argument("--review-triage-profile", help="可选：为初筛阶段指定独立的 model_profiles.json 配置（支持不同端点与密钥）")
    parser.add_argument("--assessment-model", help="覆盖 solver/judge 评测阶段模型名")
    parser.add_argument(
        "--pool", type=Path,
        default=os.environ.get("HEP_POOL", str(PROJECT_ROOT / "inputs/ams02-publications/target_study_pool.jsonl")),
    )
    parser.add_argument("--output-root", type=Path, default=os.environ.get("HEP_OUTPUT_ROOT"))
    parser.add_argument("--plan-output", type=Path, default=os.environ.get("HEP_PLAN_OUTPUT"))
    parser.add_argument("--coverage-report", type=Path, help="从已有批次报告读取未覆盖的能力，供新一批抽题")
    parser.add_argument(
        "--jobs", type=positive_int, default=os.environ.get("HEP_JOBS", "1"),
        help="同时处理的论文数；默认 1",
    )
    parser.add_argument(
        "--limit", type=positive_int, default=os.environ.get("HEP_LIMIT") or None,
        help="只处理前几篇论文",
    )
    parser.add_argument("--dry-run", action="store_true", help="只准备任务目录和请求，不调用模型")
    parser.add_argument("--show-config", action="store_true", help="显示选中的端点和模型，不调用模型")
    parser.add_argument("--prepare-only", action="store_true", help="只下载和预处理论文，不调用模型")
    parser.add_argument("--cache-workers", type=positive_int, default=2, help="论文缓存处理进程数；默认 2")
    parser.add_argument(
        "--pdf-backend", choices=("pymupdf", "mineru"), default=DEFAULT_PDF_BACKEND,
        help="主论文解析方式；默认 MinerU，已有结果直接复用",
    )
    parser.add_argument("--through", choices=("build", "review", "judge"), default="judge", help="执行到哪个阶段；默认完成 Judge")
    parser.add_argument("--build-timeout", type=positive_int, default=7200)
    parser.add_argument("--review-timeout", type=positive_int, default=1800)
    parser.add_argument("--solver-timeout", type=positive_int, default=1800)
    parser.add_argument("--judge-timeout", type=positive_int, default=900)
    return parser


def main() -> int:
    """按依赖顺序启动各阶段，失败时停止，重跑时复用已完成的有效结果。"""
    parser = build_parser()
    args = parser.parse_args()
    from researchfactory.utils.storage import atomic_write_json, read_jsonl, write_jsonl_atomic

    cache_dir = Path(os.environ["RF_CACHE_DIR"])
    if args.prepare_only:
        prepared = (args.output_root or PROJECT_ROOT / ".cache/ams02-prepared") / "target_study_pool.jsonl"
        command = [
            sys.executable, "-m", "researchfactory.recall.paper_assets", "--pool", str(args.pool),
            "--cache-dir", str(cache_dir), "--output-pool", str(prepared), "--workers", str(args.cache_workers),
            "--pdf-backend", args.pdf_backend,
        ]
        if args.limit is not None:
            command.extend(["--limit", str(args.limit)])
        return subprocess.run(command, cwd=PROJECT_ROOT, env={**os.environ, **load_tool_env()}, check=False).returncode

    profile = load_profile(args.profile, model=args.model)
    build_model = (args.build_model or profile.model).strip()
    review_model = (args.review_model or profile.model).strip()
    assessment_model = (args.assessment_model or profile.model).strip()
    triage_profile = (
        load_profile(args.review_triage_profile, model=args.review_triage_model)
        if args.review_triage_profile
        else None
    )
    triage_model = (
        args.review_triage_model
        or (triage_profile.model if triage_profile is not None else "")
        or ""
    ).strip()

    public_cfg = {
        **profile.public_config(),
        "stage_models": {
            "build": build_model,
            "review_triage": triage_model or None,
            "review_deep": review_model,
            "assessment": assessment_model,
        },
        **({"review_triage_profile": triage_profile.public_config()} if triage_profile is not None else {}),
    }
    print(json.dumps(public_cfg, ensure_ascii=False, indent=2), flush=True)
    if args.show_config:
        return 0

    # 按配置和模型分目录，便于比较不同模型的结果。
    model_slug = re.sub(r"[^A-Za-z0-9._-]+", "_", profile.model)
    output_root = args.output_root or PROJECT_ROOT / "runs/ams02-hep-taskgen" / profile.name / model_slug
    output_root = output_root.resolve()
    plan_output = args.plan_output or output_root / "hep_batch_plan.jsonl"
    prepared_pool = output_root / "prepared_pool.jsonl"
    review_root = output_root / "reviewed"
    env = profile.runtime_env()
    if triage_profile is not None:
        env["RESEARCHFACTORY_TRIAGE_API_KEY"] = triage_profile.api_key
        env["HEP_REVIEW_TRIAGE_PROVIDER"] = triage_profile.provider
        env["HEP_REVIEW_TRIAGE_BASE_URL"] = triage_profile.base_url
        env["HEP_REVIEW_TRIAGE_API"] = triage_profile.api
        env["HEP_REVIEW_TRIAGE_API_KEY_ENV"] = "RESEARCHFACTORY_TRIAGE_API_KEY"
    prior_coverage = json.loads(args.coverage_report.read_text(encoding="utf-8")) if args.coverage_report else None
    command = [sys.executable, "-m", "researchfactory"]
    cache_args = [
        sys.executable, "-m", "researchfactory.recall.paper_assets", "--pool", str(args.pool),
        "--cache-dir", str(cache_dir), "--output-pool", str(prepared_pool),
        "--workers", str(args.cache_workers),
        "--pdf-backend", args.pdf_backend,
    ]
    plan_args = ["hep-plan", "--pool", str(prepared_pool), "--output", str(plan_output)]
    if args.coverage_report:
        plan_args.extend(["--coverage-report", str(args.coverage_report.resolve())])
    task_args = [
        "taskgen", "--task-type", "researchclawbench",
        "--agent", "deepseek_harness", "--model", build_model,
        "--pool", str(prepared_pool), "--output-root", str(output_root),
        "--jobs", str(args.jobs), f"taskgen.task_timeout={args.build_timeout}",
    ]
    if args.limit is not None:
        cache_args.extend(["--limit", str(args.limit)])
    if args.dry_run:
        task_args.append("--dry-run")
    review_args = [
        "taskgen", "--phase", "review", "--task-type", "researchclawbench",
        "--agent", "deepseek_harness", "--model", review_model,
        "--input-root", str(output_root), "--output-root", str(review_root),
        "--pool", str(prepared_pool),
        "--jobs", str(args.jobs), f"taskgen.review.task_timeout={args.review_timeout}",
    ]
    if args.review_effort:
        review_args.extend(["--reasoning-effort", args.review_effort])
    if triage_model:
        review_args.extend([
            "--triage-model", triage_model,
            "--triage-timeout", str(args.review_triage_timeout),
        ])
        if args.review_triage_effort:
            review_args.extend(["--triage-effort", args.review_triage_effort])
    stages = [
        ("cache", cache_args), ("plan", command + plan_args), ("build", command + task_args),
        ("review", command + review_args),
        ("assessment", [
            sys.executable, "-m", "researchfactory.taskgen.tasks.researchclawbench.hep_assessment",
            "--review-root", str(review_root), "--build-root", str(output_root),
            "--output-root", str(output_root), "--model", assessment_model,
            "--pool", str(prepared_pool),
            "--solver-timeout", str(args.solver_timeout), "--judge-timeout", str(args.judge_timeout),
        ]),
    ]
    if args.coverage_report:
        stages[-1][1].extend(["--coverage-report", str(args.coverage_report.resolve())])
    workflow = {
        "schema_version": "researchfactory.hep_workflow.v1", "model": public_cfg,
        "stages": ["cache", "plan", "build", "review", "solver", "score", "judge", "report"],
        "through": args.through, "dry_run": args.dry_run,
        "paths": {"build": str(output_root), "review": str(review_root), "solver": str(output_root / "solver"), "score": str(output_root / "scores"), "judge": str(output_root / "judge")},
    }
    atomic_write_json(output_root / "workflow_plan.json", workflow)
    state = {"status": "running", "completed_stages": [], "current_stage": "cache"}
    stage_models = {
        "build": build_model,
        "review": review_model,
        "assessment": assessment_model,
    }
    for name, arguments in stages:
        if args.dry_run and name in {"review", "assessment"}:
            break
        state.update(current_stage=name, updated_at=datetime.now(timezone.utc).isoformat())
        atomic_write_json(output_root / "workflow_state.json", state)
        print(f"[workflow] {name}", flush=True)
        stage_env = dict(env)
        if name in stage_models:
            stage_env["DEEPSEEK_MODEL"] = stage_models[name]
            stage_env["MODEL_NAME"] = stage_models[name]
        completed = subprocess.run(arguments, cwd=PROJECT_ROOT, env=stage_env, check=False)
        if completed.returncode:
            state = json.loads((output_root / "workflow_state.json").read_text(encoding="utf-8"))
            state.update(status="failed", exit_code=completed.returncode)
            atomic_write_json(output_root / "workflow_state.json", state)
            return completed.returncode
        state["completed_stages"].extend(["solver", "score", "judge", "report"] if name == "assessment" else [name])
        if name == "cache":
            rows = read_jsonl(prepared_pool)
            route = {key: profile.public_config()[key] for key in ("provider", "base_url", "model")}
            write_jsonl_atomic(prepared_pool, [dict(row, taskgen_runtime=route) for row in rows])
        if name == "plan":
            focus_by_paper = {row["paper_id"]: row["capability_focus"] for row in read_jsonl(plan_output)}
            rows = read_jsonl(prepared_pool)
            write_jsonl_atomic(
                prepared_pool, [dict(row, capability_focus=focus_by_paper[row["paper_id"]]) for row in rows],
            )
        if name == args.through:
            break
    if not args.dry_run and args.through in {"build", "review"}:
        from researchfactory.taskgen.tasks.researchclawbench.hep_batch_report import (
            collect_batch_report,
            write_batch_report,
        )

        # 只汇总本轮输入；提前结束时也交付实际完成的阶段结果。
        target_ids = {row["paper_id"] for row in read_jsonl(prepared_pool)}
        report = collect_batch_report(
            output_root,
            review_root=review_root if args.through == "review" else None,
            target_ids=target_ids,
            prior_coverage=prior_coverage,
        )
        write_batch_report(output_root / "batch_report.json", report)
        state["completed_stages"].append("report")
    state.update(status="dry_run" if args.dry_run else "completed", current_stage=None, current_task=None)
    atomic_write_json(output_root / "workflow_state.json", state)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
