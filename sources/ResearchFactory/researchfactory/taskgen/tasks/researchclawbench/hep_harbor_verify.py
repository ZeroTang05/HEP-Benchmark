"""Harbor Verifier 阶段独立执行的确定性校验脚本。

该脚本会被导出器复制至 Harbor 题包的 `tests/hep_verify.py`，在代理退出后由
Harbor 注入容器 `/tests/` 并在完全断网环境下执行：
1. 核验 `/workspace/task` 与 `/workspace/output_contract.json` 的 SHA-256 清单，
   阻断篡改公开输入或输出契约的作弊行为；
2. 复用随包导出的 `hep_evaluator.py` 与 `hep_rubric.py` 执行确定性评分；
3. 输出完整 `evaluation.json` 至 `/logs/verifier/evaluation.json`，同时写入严格有限
   数值类型的 Harbor 标准指标文件 `/logs/verifier/reward.json`。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import sys
from typing import Any


def _sha256_file(path: Path) -> str:
    """计算单个文件的 SHA-256 摘要。"""
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def collect_public_manifest(workspace_root: Path) -> dict[str, str]:
    """扫描公开输入目录 `task/` 与 `output_contract.json` 生成确定性哈希表。"""
    manifest: dict[str, str] = {}
    task_dir = workspace_root / "task"
    if task_dir.is_dir():
        for file_path in sorted(task_dir.rglob("*")):
            if file_path.is_file():
                rel = file_path.relative_to(workspace_root).as_posix()
                manifest[rel] = _sha256_file(file_path)
    contract_path = workspace_root / "output_contract.json"
    if contract_path.is_file():
        manifest["output_contract.json"] = _sha256_file(contract_path)
    return manifest


def verify_public_manifest(workspace_root: Path, expected_manifest: dict[str, str]) -> list[str]:
    """比对当前工作区公开输入与导出时锁定的哈希清单，返回差异明细。"""
    actual = collect_public_manifest(workspace_root)
    diffs: list[str] = []
    for rel, expected_sha in sorted(expected_manifest.items()):
        actual_sha = actual.get(rel)
        if actual_sha is None:
            diffs.append(f"missing public input: {rel}")
        elif actual_sha != expected_sha:
            diffs.append(f"modified public input: {rel}")
    for rel in sorted(actual):
        if rel not in expected_manifest:
            diffs.append(f"unexpected file added inside public input: {rel}")
    return diffs


def _compute_numeric_pass_rate(checks: list[dict[str, Any]], fallback_score: float) -> float:
    """计算数值校验项通过率；若无数值校验项则回退为确定性总分。"""
    numeric = [item for item in checks if str(item.get("name", "")).startswith("numeric:")]
    if not numeric:
        return fallback_score
    passed = sum(1 for item in numeric if item.get("passed") is True)
    return round(passed / len(numeric), 6)


def _finite_float(value: Any, default: float = 0.0) -> float:
    """保证写入 reward.json 的浮点数为有限实数。"""
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    return num if math.isfinite(num) else default


def run_verifier(
    *,
    tests_root: Path,
    workspace_root: Path,
    logs_verifier_dir: Path,
) -> tuple[dict[str, Any], dict[str, float | int]]:
    """执行完整 Verifier 校验并将 evaluation.json 与 reward.json 写入目标目录。"""
    rf_eval_root = tests_root / "rf_eval"
    if rf_eval_root.is_dir() and str(rf_eval_root) not in sys.path:
        sys.path.insert(0, str(rf_eval_root))

    from researchfactory.taskgen.tasks.researchclawbench.hep_evaluator import CONTRACT as EVALUATOR

    logs_verifier_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = tests_root / "public_manifest.json"
    tamper_diffs: list[str] = []
    if manifest_path.is_file():
        expected_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        tamper_diffs = verify_public_manifest(workspace_root, expected_manifest)

    if tamper_diffs:
        evaluation: dict[str, Any] = {
            "schema_version": "researchfactory.hep_evaluation_result.v1",
            "passed": False,
            "score": 0.0,
            "tampered_public_inputs": True,
            "checks": [
                {
                    "name": "integrity:public_inputs",
                    "passed": False,
                    "message": "; ".join(tamper_diffs[:10]),
                }
            ],
        }
        reward: dict[str, float | int] = {
            "reward": 0.0,
            "deterministic_score": 0.0,
            "deterministic_passed": 0,
            "numeric_pass_rate": 0.0,
            "public_inputs_intact": 0,
        }
    else:
        solution_root = workspace_root / "solution"
        result = EVALUATOR.evaluate(tests_root, solution_root)
        evaluation = result.to_dict()
        score = _finite_float(evaluation.get("score"), 0.0)
        passed = bool(evaluation.get("passed"))
        numeric_rate = _compute_numeric_pass_rate(list(evaluation.get("checks") or []), score)
        reward = {
            "reward": score,
            "deterministic_score": score,
            "deterministic_passed": 1 if passed else 0,
            "numeric_pass_rate": _finite_float(numeric_rate, score),
            "public_inputs_intact": 1,
        }

    (logs_verifier_dir / "evaluation.json").write_text(
        json.dumps(evaluation, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (logs_verifier_dir / "reward.json").write_text(
        json.dumps(reward, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return evaluation, reward


def main(argv: list[str] | None = None) -> int:
    """命令行入口：供 Harbor `tests/test.sh` 调用。"""
    parser = argparse.ArgumentParser(description="HEP Harbor Verifier deterministic scorer")
    parser.add_argument("--tests-root", type=Path, default=Path("/tests"))
    parser.add_argument("--workspace-root", type=Path, default=Path("/workspace"))
    parser.add_argument("--logs-dir", type=Path, default=Path("/logs/verifier"))
    args = parser.parse_args(argv)
    evaluation, reward = run_verifier(
        tests_root=args.tests_root,
        workspace_root=args.workspace_root,
        logs_verifier_dir=args.logs_dir,
    )
    print(
        json.dumps(
            {
                "reward": reward,
                "passed": evaluation.get("passed"),
                "score": evaluation.get("score"),
                "check_count": len(evaluation.get("checks") or []),
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
