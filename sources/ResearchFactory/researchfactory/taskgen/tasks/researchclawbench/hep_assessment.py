"""审核通过后自动运行真实 Solver、数值评分和科学 Judge，并保存可恢复的阶段记录。"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import uuid
from pathlib import Path
from datetime import datetime, timezone
from typing import Any

from researchfactory.core.cache import Cache
from researchfactory.recall.paper_assets import sha256_file
from researchfactory.taskgen.core.registry import get_agent
from researchfactory.taskgen.core.runner import _review_sources
from researchfactory.taskgen.core.types import TaskGenJob
from researchfactory.taskgen.tasks.researchclawbench.contract import CONTRACT
from researchfactory.taskgen.tasks.researchclawbench.hep_batch_report import collect_batch_report, write_batch_report
from researchfactory.taskgen.tasks.researchclawbench.hep_evaluator import CONTRACT as EVALUATOR, MIN_FIGURE_PIXELS
from researchfactory.taskgen.tasks.researchclawbench.hep_judge import (
    observable_trace, run_hep_judge, uses_trace, validate_judgement,
)
from researchfactory.utils.storage import atomic_write_json, read_jsonl

SOLVER_POLICY = """Solve the scientific task in `task/task_info.json` using the staged public inputs.

## Read the task and submission contract

Read the task and `output_contract.json` before starting. Use the staged materials
under `task/` and the preinstalled tools in this sandboxed workspace (including the
`mcp__root__*` CERN ROOT MCP tools and native `PyROOT` / `uproot` when working with
`.root` inputs). Do not modify the inputs or contract, inspect parent directories,
install packages, or access the network or hidden evaluation materials.

For each entry in `required_outputs`, locate its destination inside `solution/`.
A path starting with `solution/` is already relative to the workspace, so
`solution/report.json` and `report.json` both name `solution/report.json`.
Preserve any subdirectory below `solution/` and the exact filename and format.

## Plan the work

After reading the task and inspecting the public inputs, use `todo_write` to
record a short, task-specific plan. Name the concrete data or evidence you will
use, the main steps in order, and how you will check the result.
Record the plan successfully before starting the main analysis or writing the
answer. Update the checklist as work progresses. When new evidence changes the
approach, revise the affected steps and record what prompted the change.
If the task asks for predictions or competing explanations, state them before
running the relevant tests.

## Solve and submit

Use the definitions, units, bins, uncertainty treatment and correlation assumptions
specified by the task. Save executable analysis code in `solution/` for any
computation and generate the requested figures from the data. Explain unresolved
parts in the report without inventing data or results.

Write each deliverable in the declared format. In a JSON file, use the exact field
names and structure specified by `required_keys` and `numeric_fields`. Each numeric
field lists its output file and a JSON pointer. For example, `/fit/slope` means the
`slope` key inside the `fit` object. Store each computed number as a finite JSON
number, with units and meaning defined by the task.

Before finishing, open the submitted files. Check that each required file is at its
declared destination, that JSON files parse and contain the required fields at the
declared locations, and that any required figures are readable and agree with the
reported results.
"""


def record_phase(root: Path, phase: str, task: str) -> None:
    """记录解题、评分、评审的实时位置，错误时保留准确阶段。"""
    path = root / "workflow_state.json"
    state = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"status": "running", "completed_stages": []}
    state.update(current_stage=phase, current_task=task, updated_at=datetime.now(timezone.utc).isoformat())
    atomic_write_json(path, state)


def tree_digest(root: Path) -> str:
    """目录中文件名和内容共同决定阶段输入是否变化。"""
    return Cache.key([
        (path.relative_to(root).as_posix(), sha256_file(path))
        for path in sorted(root.rglob("*")) if path.is_file()
    ])


def public_output_contract(task_root: Path) -> dict[str, Any]:
    """公开提交格式，不暴露参考答案、评分容差和内部参考键名。"""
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


def _cached_stage(root: Path, fingerprint: str) -> dict[str, Any] | None:
    """只复用输入和产物都未变化的已完成阶段。"""
    marker = root / "_meta.json"
    if not marker.is_file():
        return None
    record = json.loads(marker.read_text(encoding="utf-8"))
    if record["input_fingerprint"] != fingerprint or record["status"] != "ok":
        return None
    if tree_digest(Path(record["artifacts"])) != record["artifacts_sha256"]:
        raise ValueError(f"已完成阶段的产物被修改：{root}")
    return record


def _set_tree_readonly(paths: tuple[Path, ...], *, readonly: bool) -> None:
    """在 Solver 执行期间锁定公开输入只读，防止模型误写临时文件到 task/，结束后恢复权限便于清理。"""
    for target in paths:
        if target.is_file():
            os.chmod(target, 0o444 if readonly else 0o644)
        elif target.is_dir():
            # 设只读时先改文件再改子目录（自底向上），恢复写权限时先改父目录再改文件（自顶向下）。
            entries = sorted(target.rglob("*"), key=lambda p: len(p.parts), reverse=readonly)
            ordered = [*entries, target] if readonly else [target, *entries]
            for item in ordered:
                if item.is_symlink():
                    continue
                if item.is_dir():
                    os.chmod(item, 0o555 if readonly else 0o755)
                elif item.is_file():
                    os.chmod(item, 0o444 if readonly else 0o644)


def run_solver(
    task_root: Path,
    root: Path,
    *,
    model: str,
    timeout: int,
    sandbox: str | None = None,
    harbor_env: str | None = None,
) -> dict[str, Any]:
    """在强隔离沙箱或独立目录中运行解题代理，只提供公开材料和提交格式。"""
    effective_sandbox = (sandbox or os.environ.get("HEP_SOLVER_SANDBOX") or "harbor").strip()
    effective_harbor_env = (harbor_env or os.environ.get("HEP_HARBOR_ENV") or "docker").strip()
    contract = public_output_contract(task_root)
    public_hash = Cache.key(
        sha256_file(task_root / "task_info.json"),
        tree_digest(task_root / "data"), tree_digest(task_root / "related_work"),
    )
    fingerprint = Cache.key(
        "hep_solver.v4", effective_sandbox, effective_harbor_env if effective_sandbox == "harbor" else "",
        public_hash, contract, SOLVER_POLICY, model,
        os.environ.get("DEEPSEEK_PROVIDER"), os.environ.get("DEEPSEEK_BASE_URL"),
    )
    cached = _cached_stage(root, fingerprint)
    if cached is not None:
        return cached
    workspace = root / "attempts" / uuid.uuid4().hex[:12]
    workspace.mkdir(parents=True)
    public = workspace / "task"
    CONTRACT.export_public(task_root, public)
    contract_path = workspace / "output_contract.json"
    atomic_write_json(contract_path, contract)
    output = workspace / "solution"
    output.mkdir()
    immutable = Cache.key(tree_digest(public), sha256_file(contract_path))
    atomic_write_json(
        root / "_meta.json",
        {"status": "running", "input_fingerprint": fingerprint, "workspace": str(workspace), "sandbox": effective_sandbox},
    )
    _set_tree_readonly((public, contract_path), readonly=True)
    extra: dict[str, Any] = {"enable_root_mcp": True, "sandbox": effective_sandbox}
    if effective_sandbox == "harbor":
        extra["task_root"] = str(task_root.resolve())
        extra["harbor_env"] = effective_harbor_env
    try:
        result = get_agent("deepseek_harness").generate(TaskGenJob(
            target={"target_id": "public-hep-task"}, workspace=workspace,
            prompt=SOLVER_POLICY, task_type="hep_solver", model=model,
            max_turns=120, timeout=timeout,
            extra=extra,
        ))
    finally:
        _set_tree_readonly((public, contract_path), readonly=False)
    if not result.ok:
        raise RuntimeError(f"Solver 运行失败：{result.status}: {result.message}")
    if immutable != Cache.key(tree_digest(public), sha256_file(workspace / "output_contract.json")):
        raise ValueError("Solver 修改了公开输入或提交格式")
    dsh_result = result.meta["result"]
    record: dict[str, Any] = {
        "status": "ok", "input_fingerprint": fingerprint, "workspace": str(workspace),
        "sandbox": effective_sandbox,
        "artifacts": str(output), "artifacts_sha256": tree_digest(output),
        "model": model, "duration_s": result.duration_s,
        "event_count": dsh_result["event_count"],
        "events_path": dsh_result["events_path"],
    }
    if dsh_result.get("trajectory_path"):
        record["trajectory_path"] = dsh_result["trajectory_path"]
    if dsh_result.get("harbor_evaluation_path"):
        record["harbor_evaluation_path"] = dsh_result["harbor_evaluation_path"]
    if dsh_result.get("harbor_reward") is not None:
        record["harbor_reward"] = dsh_result["harbor_reward"]
    atomic_write_json(root / "_meta.json", record)
    return record


def run_assessment(
    task_root: Path, output_root: Path, *, model: str, solver_timeout: int, judge_timeout: int,
) -> dict[str, Any]:
    """数值未通过仍交给 Judge 解释，运行错误则直接终止。"""
    name = task_root.parent.name
    record_phase(output_root, "solver", name)
    print(f"[solver] {name}", flush=True)
    solver = run_solver(task_root, output_root / "solver" / name, model=model, timeout=solver_timeout)
    record_phase(output_root, "score", name)
    harbor_eval_path = Path(solver["harbor_evaluation_path"]) if solver.get("harbor_evaluation_path") else None
    if harbor_eval_path is not None and harbor_eval_path.is_file():
        evaluation = json.loads(harbor_eval_path.read_text(encoding="utf-8"))
    else:
        evaluation = EVALUATOR.evaluate(task_root, Path(solver["artifacts"])).to_dict()
    events_path = Path(solver["events_path"])
    solver_trace = (
        observable_trace(events_path)
        if uses_trace(evaluation.get("rubric", []), evaluation.get("critical_gates"))
        else None
    )
    score_root = output_root / "scores" / name
    score_path = score_root / "evaluation.json"
    atomic_write_json(score_path, evaluation)
    print(f"[score] {name}: {evaluation['score']:.4f}, passed={evaluation['passed']}", flush=True)

    judge_root = output_root / "judge" / name
    record_phase(output_root, "judge", name)
    fingerprint = Cache.key(
        "hep_judge.v2", solver["artifacts_sha256"], public_output_contract(task_root), solver_trace,
        sha256_file(task_root / "task_info.json"), tree_digest(task_root / "data"),
        tree_digest(task_root / "related_work"), evaluation, model,
        Path(__file__).with_name("hep_judge.py").read_text(encoding="utf-8"),
        os.environ.get("DEEPSEEK_PROVIDER"), os.environ.get("DEEPSEEK_BASE_URL"),
    )
    cached = _cached_stage(judge_root, fingerprint)
    if cached is None:
        print(f"[judge] {name}", flush=True)
        workspace = judge_root / "attempts" / uuid.uuid4().hex[:12]
        atomic_write_json(judge_root / "_meta.json", {"status": "running", "input_fingerprint": fingerprint, "workspace": str(workspace)})
        result = run_hep_judge(
            task_root=task_root, solver_root=Path(solver["artifacts"]), evaluation_path=score_path,
            workspace=workspace, model=model, timeout=judge_timeout,
            solver_trace=solver_trace, solver_events_path=events_path,
        )
        if not result.ok:
            raise RuntimeError(f"Judge 运行失败：{result.status}: {result.message}")
        # 复用检查只核对最终报告，运行轨迹仍独立保留。
        artifacts = judge_root / "result"
        artifacts.mkdir(exist_ok=True)
        shutil.copy2(workspace / "judge_result.json", artifacts / "judge_result.json")
        atomic_write_json(judge_root / "_meta.json", {
            "status": "ok", "input_fingerprint": fingerprint, "workspace": str(workspace),
            "artifacts": str(artifacts), "artifacts_sha256": tree_digest(artifacts),
            "model": model, "duration_s": result.duration_s,
        })
    judgement = validate_judgement(
        judge_root / "result/judge_result.json",
        evaluation,
        solver_trace=solver_trace,
        solver_events_path=events_path,
    )
    atomic_write_json(judge_root / "judge_result.json", judgement)
    return {"workspace": name, "evaluation": evaluation, "judgement": judgement}


def main() -> int:
    """对已审核通过的任务执行完整评估并汇总。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--review-root", type=Path, required=True)
    parser.add_argument("--build-root", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--pool", type=Path, help="仅评估本轮论文清单中的任务")
    parser.add_argument("--coverage-report", type=Path, help="合并已有题包的能力覆盖")
    parser.add_argument("--solver-timeout", type=int, default=1800)
    parser.add_argument("--judge-timeout", type=int, default=900)
    args = parser.parse_args()
    target_ids = {row["paper_id"] for row in read_jsonl(args.pool)} if args.pool else None
    prior_coverage = json.loads(args.coverage_report.read_text(encoding="utf-8")) if args.coverage_report else None
    tasks = []
    for source in _review_sources(args.build_root, "researchclawbench", None, target_ids):
        name = source.meta.get("task_workspace_name", source.workspace.name)
        directory = args.review_root / name
        meta = json.loads((directory / "_meta.json").read_text(encoding="utf-8"))
        if (meta["target_id"] != source.meta["target_id"]
                or Path(meta["source_workspace"]).resolve() != source.workspace.resolve()
                or not meta["validation_ok"] or meta["status"] not in {"ok", "rejected"}):
            raise ValueError(f"缺少本轮有效的任务审核结果：{directory}")
        if meta["status"] == "ok":
            tasks.append(directory / "task")
    def write_report() -> None:
        report = collect_batch_report(
            args.build_root, review_root=args.review_root,
            score_root=args.output_root / "scores", judge_root=args.output_root / "judge",
            solver_root=args.output_root / "solver", target_ids=target_ids,
            prior_coverage=prior_coverage,
        )
        write_batch_report(args.output_root / "batch_report.json", report)

    write_report()
    for task in tasks:
        run_assessment(task, args.output_root, model=args.model, solver_timeout=args.solver_timeout, judge_timeout=args.judge_timeout)
        record_phase(args.output_root, "report", task.parent.name)
        write_report()
    state_path = args.output_root / "workflow_state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state.update(status="completed", current_stage=None, current_task=None)
    atomic_write_json(state_path, state)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
