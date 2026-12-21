"""对任意已审校通过的 HEP 题库执行并行 Solver 解题、确定性数值评分与工具调用指标统计。"""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import threading
import time
import traceback
from typing import Any

from dotenv import dotenv_values

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "scripts"))
sys.path.insert(0, str(PROJECT_ROOT / "sources/ResearchFactory"))

from model_profiles import load_profile  # noqa: E402
from researchfactory.taskgen.tasks.researchclawbench.hep_assessment import run_solver  # noqa: E402
from researchfactory.taskgen.tasks.researchclawbench.hep_evaluator import CONTRACT as EVALUATOR  # noqa: E402
from researchfactory.taskgen.tasks.researchclawbench.hep_trace_metrics import (  # noqa: E402
    aggregate_tool_call_metrics,
    compute_tool_call_metrics,
)
from researchfactory.utils.storage import atomic_write_json  # noqa: E402


def discover_reviewed_tasks(review_root: Path, *, task_names: list[str] | None = None, limit: int | None = None) -> list[tuple[str, Path]]:
    """扫描 review_root 下所有审校通过（status=ok 且 validation_ok=True）的任务包。"""
    if not review_root.is_dir():
        raise FileNotFoundError(f"审校目录不存在：{review_root}")
    selected_set = set(task_names) if task_names else None
    tasks: list[tuple[str, Path]] = []
    for meta_path in sorted(review_root.glob("*/_meta.json")):
        ws = meta_path.parent
        if selected_set is not None and ws.name not in selected_set:
            continue
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        if meta.get("status") == "ok" and meta.get("validation_ok") is True and (ws / "task/task_info.json").is_file():
            tasks.append((ws.name, ws / "task"))
            if limit is not None and len(tasks) >= limit:
                break
    if not tasks:
        raise ValueError(f"未在 {review_root} 中找到审校通过的任务包")
    return tasks


def solve_and_score_one(
    name: str,
    task_root: Path,
    output_root: Path,
    *,
    model: str,
    solver_timeout: int,
    sandbox: str = "harbor",
    harbor_env: str = "docker",
) -> dict[str, Any]:
    """对单道任务执行 Solver 解题、确定性数值评分与工具调用轨迹统计，单题失败不中断整批。"""
    solver_dir = output_root / "solver" / name
    score_dir = output_root / "scores" / name
    status_path = solver_dir / "solver_status.json"
    started = time.monotonic()
    try:
        solver_record = run_solver(
            task_root,
            solver_dir,
            model=model,
            timeout=solver_timeout,
            sandbox=sandbox,
            harbor_env=harbor_env,
        )
        harbor_eval_path = (
            Path(solver_record["harbor_evaluation_path"])
            if solver_record.get("harbor_evaluation_path")
            else None
        )
        if harbor_eval_path is not None and harbor_eval_path.is_file():
            evaluation = json.loads(harbor_eval_path.read_text(encoding="utf-8"))
        else:
            evaluation = EVALUATOR.evaluate(task_root, Path(solver_record["artifacts"])).to_dict()
        atomic_write_json(score_dir / "evaluation.json", evaluation)

        events_path = Path(solver_record["events_path"])
        tool_metrics = compute_tool_call_metrics(events_path) if events_path.is_file() else None
        if tool_metrics is not None:
            atomic_write_json(solver_dir / "tool_call_metrics.json", tool_metrics)

        task_info = json.loads((task_root / "task_info.json").read_text(encoding="utf-8"))
        hep_task = task_info.get("hep_task") or {}
        eval_checks = evaluation.get("checks") or []
        outcome: dict[str, Any] = {
            "workspace": name,
            "status": "ok",
            "model": model,
            "sandbox": solver_record.get("sandbox", sandbox),
            "difficulty": hep_task.get("difficulty"),
            "primary_task_type": hep_task.get("primary_task_type"),
            "duration_s": round(float(solver_record.get("duration_s") or (time.monotonic() - started)), 2),
            "event_count": solver_record.get("event_count"),
            "deterministic_score": evaluation.get("score"),
            "deterministic_passed": evaluation.get("passed"),
            "numeric_check_count": sum(1 for c in eval_checks if str(c.get("name", "")).startswith("numeric:")),
            "consistency_check_count": sum(1 for c in eval_checks if str(c.get("name", "")).startswith("consistency:")),
            "distinct_check_count": sum(1 for c in eval_checks if str(c.get("name", "")).startswith("distinct:")),
            "tool_call_metrics": tool_metrics,
        }
    except Exception as exc:  # noqa: BLE001 - 单题异常隔离，防止整批中断
        solver_dir.mkdir(parents=True, exist_ok=True)
        (solver_dir / "solver_error.log").write_text(traceback.format_exc(), encoding="utf-8")
        outcome = {
            "workspace": name,
            "status": "failed",
            "model": model,
            "duration_s": round(time.monotonic() - started, 2),
            "error_type": type(exc).__name__,
            "error": str(exc)[:1000],
        }
    atomic_write_json(status_path, outcome)
    return outcome


def write_summary_report(
    output_root: Path,
    *,
    review_root: Path,
    model: str,
    profile_name: str,
    total_tasks: int,
    outcomes: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """实时汇总全量 Solver 解题进度、确定性得分与工具调用指标。"""
    entries = [outcomes[name] for name in sorted(outcomes)]
    status_counts = Counter(e.get("status", "unknown") for e in entries)
    ok_entries = [e for e in entries if e.get("status") == "ok"]
    det_scores = [float(e["deterministic_score"]) for e in ok_entries if isinstance(e.get("deterministic_score"), (int, float))]
    det_passed = sum(1 for e in ok_entries if e.get("deterministic_passed") is True)
    numeric_ok = [e for e in ok_entries if (e.get("numeric_check_count") or 0) > 0]
    numeric_passed = sum(1 for e in numeric_ok if e.get("deterministic_passed") is True)
    tool_items = [e["tool_call_metrics"] for e in ok_entries if isinstance(e.get("tool_call_metrics"), dict)]

    report = {
        "schema_version": "researchfactory.hep_solver_batch_report.v1",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "profile": profile_name,
        "model": model,
        "review_root": str(review_root),
        "total_tasks": total_tasks,
        "completed_count": len(entries),
        "status_counts": dict(sorted(status_counts.items())),
        "deterministic_passed_all": det_passed,
        "deterministic_pass_rate_all": round(det_passed / len(ok_entries), 4) if ok_entries else None,
        "deterministic_mean_score_all": round(sum(det_scores) / len(det_scores), 4) if det_scores else None,
        "numeric_tasks_completed": len(numeric_ok),
        "numeric_tasks_passed": numeric_passed,
        "numeric_pass_rate": round(numeric_passed / len(numeric_ok), 4) if numeric_ok else None,
        "avg_duration_s": round(sum(float(e.get("duration_s") or 0.0) for e in ok_entries) / len(ok_entries), 1) if ok_entries else None,
        "tool_call_summary": aggregate_tool_call_metrics(tool_items) if tool_items else None,
        "entries": entries,
    }
    atomic_write_json(output_root / "solver_batch_report.json", report)
    return report


def main() -> int:
    """加载指定模型 profile 并对目标审校题库执行并行 Solver 评测。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review-root", type=Path, required=True, help="包含已审校通过任务子目录的 reviewed/ 路径")
    parser.add_argument("--output-root", type=Path, required=True, help="Solver 解题与评分输出目录")
    parser.add_argument("--profile", default="sage", help="config/model_profiles.json 中的配置名（如 sage / local / gpt）")
    parser.add_argument("--model", help="可选：覆盖 profile 默认模型名")
    parser.add_argument("--reasoning-effort", help="可选：模型推理强度（如 low / medium / high）")
    parser.add_argument("--workers", type=int, default=4, help="并发解题线程数，默认 4")
    parser.add_argument("--solver-timeout", type=int, default=1800, help="单题 Solver 超时秒数，默认 1800")
    parser.add_argument(
        "--sandbox",
        choices=("harbor", "local"),
        default=os.environ.get("HEP_SOLVER_SANDBOX", "harbor"),
        help="Solver 隔离运行环境，默认 harbor（Harbor 容器化沙箱评测后端）",
    )
    parser.add_argument(
        "--env",
        dest="harbor_env",
        choices=("docker", "daytona", "modal"),
        default=os.environ.get("HEP_HARBOR_ENV", "docker"),
        help="Harbor 执行环境后端，默认 docker（可切换 daytona / modal 云端沙箱）",
    )
    parser.add_argument("--limit", type=int, help="仅运行前 N 道题（小规模试实验）")
    parser.add_argument("--task", action="append", dest="tasks", help="仅运行指定任务目录名（可多次传参）")
    parser.add_argument("--retry-failed", action="store_true", help="重跑此前状态为 failed 的任务")
    parser.add_argument("--no-proxy", action="store_true", help="显式清除 HTTP/HTTPS/ALL 代理环境变量（直连国内接口）")
    args = parser.parse_args()

    if args.workers <= 0 or args.solver_timeout <= 0:
        raise ValueError("--workers 和 --solver-timeout 必须大于 0")

    profile = load_profile(args.profile, model=args.model)
    runtime_env = profile.runtime_env()
    # 同步该 profile 对应 env 文件里的可选 DEEPSEEK_CONTEXT_WINDOW（若调用方未显式覆盖）。
    env_file_vals = dotenv_values(profile.env_file, interpolate=False)
    if env_file_vals.get("DEEPSEEK_CONTEXT_WINDOW") and not os.environ.get("DEEPSEEK_CONTEXT_WINDOW"):
        runtime_env["DEEPSEEK_CONTEXT_WINDOW"] = str(env_file_vals["DEEPSEEK_CONTEXT_WINDOW"]).strip()
    if args.reasoning_effort:
        runtime_env["REASONING_EFFORT"] = args.reasoning_effort.strip()
    elif env_file_vals.get("REASONING_EFFORT") and not os.environ.get("REASONING_EFFORT"):
        runtime_env["REASONING_EFFORT"] = str(env_file_vals["REASONING_EFFORT"]).strip()
    os.environ.update(runtime_env)
    if args.no_proxy:
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
            os.environ.pop(key, None)
        os.environ["HEP_SANDBOX_UPSTREAM_PROXY"] = "none"

    review_root = args.review_root.resolve()
    output_root = args.output_root.resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    tasks = discover_reviewed_tasks(review_root, task_names=args.tasks, limit=args.limit)

    print(json.dumps({
        **profile.public_config(),
        "reasoning_effort": os.environ.get("REASONING_EFFORT"),
        "context_window": os.environ.get("DEEPSEEK_CONTEXT_WINDOW"),
        "proxy_cleared": args.no_proxy,
        "sandbox": args.sandbox,
        "harbor_env": args.harbor_env if args.sandbox == "harbor" else None,
        "workers": args.workers,
        "solver_timeout": args.solver_timeout,
        "task_count": len(tasks),
        "output_root": str(output_root),
    }, ensure_ascii=False, indent=2), flush=True)

    outcomes: dict[str, dict[str, Any]] = {}
    pending: list[tuple[str, Path]] = []
    for name, task_root in tasks:
        status_path = output_root / "solver" / name / "solver_status.json"
        if status_path.is_file():
            prev = json.loads(status_path.read_text(encoding="utf-8"))
            if prev.get("status") == "ok" and prev.get("model") == profile.model:
                outcomes[name] = prev
                continue
            if prev.get("status") == "failed" and not args.retry_failed:
                outcomes[name] = prev
                continue
        pending.append((name, task_root))

    print(f"Solver 批次启动：total={len(tasks)}, resumed_ok={len(outcomes)}, pending={len(pending)}, workers={args.workers}", flush=True)
    lock = threading.Lock()
    write_summary_report(
        output_root, review_root=review_root, model=profile.model,
        profile_name=profile.name, total_tasks=len(tasks), outcomes=outcomes,
    )

    done_counter = len(outcomes)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        future_map = {
            pool.submit(
                solve_and_score_one, name, task_root, output_root,
                model=profile.model, solver_timeout=args.solver_timeout,
                sandbox=args.sandbox, harbor_env=args.harbor_env,
            ): name
            for name, task_root in pending
        }
        for future in as_completed(future_map):
            name = future_map[future]
            result = future.result()
            with lock:
                outcomes[name] = result
                done_counter += 1
                write_summary_report(
                    output_root, review_root=review_root, model=profile.model,
                    profile_name=profile.name, total_tasks=len(tasks), outcomes=outcomes,
                )
                if result["status"] == "ok":
                    tc = result.get("tool_call_metrics") or {}
                    print(
                        f"[{done_counter}/{len(tasks)}] ok: {name} "
                        f"det_score={result['deterministic_score']:.4f} passed={result['deterministic_passed']} "
                        f"tools={tc.get('total_calls', 0)}({tc.get('success_rate', 0.0):.1%}) "
                        f"time={result['duration_s']}s",
                        flush=True,
                    )
                else:
                    print(
                        f"[{done_counter}/{len(tasks)}] failed: {name} "
                        f"{result.get('error_type')}: {result.get('error', '')[:160]}",
                        flush=True,
                    )

    final_report = write_summary_report(
        output_root, review_root=review_root, model=profile.model,
        profile_name=profile.name, total_tasks=len(tasks), outcomes=outcomes,
    )
    print(f"Solver 批次完成：{final_report['status_counts']}", flush=True)
    return 0 if final_report["status_counts"].get("failed", 0) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
