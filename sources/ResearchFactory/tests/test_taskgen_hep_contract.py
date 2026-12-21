"""HEP 数据合同的确定性验收。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import uproot

from researchfactory.taskgen.tasks.researchclawbench.contract import CONTRACT
from researchfactory.taskgen.tasks.researchclawbench.hep_evaluator import CONTRACT as HEP_EVALUATOR
from researchfactory.__main__ import main


def _write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _base_package(root: Path, *, rows: str) -> tuple[Path, Path]:
    data = root / "data"
    related = root / "related_work"
    images = root / "target_study" / "images"
    data.mkdir(parents=True)
    related.mkdir(parents=True)
    images.mkdir(parents=True)
    observable = data / "observable.csv"
    observable.write_text(rows, encoding="utf-8")
    (root / "target_study" / "paper.pdf").write_bytes(b"%PDF-1.4 target")
    (related / "paper_000.pdf").write_bytes(b"%PDF-1.5 related")
    (images / "figure.png").write_bytes(b"\x89PNG\r\n")
    _write_json(
        root / "target_study" / "checklist.json",
        [
            {"type": "text", "content": "fit parameters", "weight": 0.4, "path": None},
            {"type": "text", "content": "uncertainties", "weight": 0.3, "path": None},
            {"type": "image", "content": "fit figure", "weight": 0.3, "path": "images/figure.png"},
        ],
    )
    return data, observable


def _valid_metadata() -> dict[str, object]:
    return {
        "schema_version": "researchfactory.hep_data_metadata.v1",
        "observable": "proton_flux",
        "independent_variable": {
            "name": "rigidity",
            "unit": "GV",
            "binning": "bin_edges",
            "columns": {"low": "bin_low", "high": "bin_high"},
        },
        "value": {
            "name": "flux",
            "unit": "m^-2 s^-1 sr^-1 GV^-1",
            "column": "flux",
            "quantity_type": "differential",
        },
        "uncertainties": [
            {"name": "statistical", "column": "stat_error", "unit": "same_as_value"},
            {"name": "systematic_total", "column": "syst_error", "unit": "same_as_value"},
        ],
        "correlations": {"available": False, "assumption": "diagonal_only"},
        "missing_value_policy": "blank_is_missing",
        "positive_value_required_for_log_fit": True,
    }


def _attach_hep_contract(data: Path, observable: Path) -> None:
    _write_json(data / "observable.metadata.json", _valid_metadata())
    _write_json(
        data / "source_provenance.json",
        {
            "schema_version": "researchfactory.hep_source_provenance.v1",
            "files": [
                {
                    "path": "observable.csv",
                    "sha256": hashlib.sha256(observable.read_bytes()).hexdigest(),
                    "source_url": "https://example.invalid/ams/observable.csv",
                    "source_type": "measurement_input",
                }
            ],
        },
    )
    _write_json(
        data.parent / "task_info.json",
        {
            "task": "Fit the supplied proton flux spectrum and report uncertainties.",
            "hep_data_contract": "v1",
            "hep_task": {
                "primary_task_type": "spectrum_fit",
                "secondary_task_types": ["systematics_propagation"],
                "observable": "proton_flux",
                "independent_variable": "rigidity_GV",
                "required_inputs": ["bin_low", "bin_high", "flux", "stat_error", "syst_error"],
                "required_outputs": ["fit_parameters", "uncertainty_interval", "report"],
                "difficulty": "applied",
            },
            "data": [
                {
                    "name": "observable.csv",
                    "path": "./data/observable.csv",
                    "type": "measurement_data",
                    "metadata": "./data/observable.metadata.json",
                    "provenance": "./data/source_provenance.json",
                }
            ],
        },
    )
    evaluator = data.parent / "target_study" / "evaluator"
    evaluator.mkdir()
    _write_json(
        evaluator / "schema.json",
        {
            "schema_version": "researchfactory.hep_evaluator.v1",
            "required_outputs": [
                {
                    "path": "fit_parameters.json",
                    "format": "json",
                    "description": "Fitted spectrum parameters.",
                }
            ],
            "numeric_checks": [
                {
                    "name": "slope",
                    "output": "fit_parameters.json",
                    "json_pointer": "/slope",
                    "reference": "slope",
                    "abs_tolerance": 0.1,
                }
            ],
        },
    )
    _write_json(
        evaluator / "reference.json",
        {
            "schema_version": "researchfactory.hep_evaluator_reference.v1",
            "values": {"slope": -2.7},
        },
    )


def test_valid_hep_measurement_table_passes(tmp_path: Path) -> None:
    root = tmp_path / "task"
    data, observable = _base_package(
        root,
        rows="bin_low,bin_high,flux,stat_error,syst_error\n1,2,10,0.2,0.5\n2,4,8,0.3,0.4\n",
    )
    _attach_hep_contract(data, observable)

    result = CONTRACT.validate(root)

    assert result.ok, [issue.message for issue in result.errors]


def test_hep_sidecars_are_referenced_as_attached_data(tmp_path: Path) -> None:
    root = tmp_path / "task"
    data, observable = _base_package(root, rows="bin_low,bin_high,flux,stat_error,syst_error\n1,2,10,0.2,0.5\n")
    _attach_hep_contract(data, observable)

    codes = {issue.code for issue in CONTRACT.validate(root).errors}

    assert "data_unreferenced" not in codes


def test_hep_metadata_requires_units_differential_quantity_and_two_errors(tmp_path: Path) -> None:
    root = tmp_path / "task"
    data, observable = _base_package(root, rows="bin_low,bin_high,flux,stat_error\n1,2,10,0.2\n")
    _attach_hep_contract(data, observable)
    metadata = _valid_metadata()
    metadata["independent_variable"]["unit"] = ""
    metadata["value"]["quantity_type"] = "integrated"
    metadata["uncertainties"] = [{"name": "statistical", "column": "stat_error", "unit": "same_as_value"}]
    _write_json(data / "observable.metadata.json", metadata)

    codes = {issue.code for issue in CONTRACT.validate(root).errors}

    assert {"hep_independent_variable", "hep_quantity_type", "hep_systematic_error_missing"} <= codes


def test_hep_table_rejects_overlapping_bins_and_nonpositive_log_values(tmp_path: Path) -> None:
    root = tmp_path / "task"
    data, observable = _base_package(
        root,
        rows="bin_low,bin_high,flux,stat_error,syst_error\n1,3,-1,0.2,0.5\n2,4,8,0.3,0.4\n",
    )
    _attach_hep_contract(data, observable)

    codes = {issue.code for issue in CONTRACT.validate(root).errors}

    assert {"hep_bin_overlap", "hep_log_value"} <= codes


def test_hep_provenance_hash_must_match_measurement_input(tmp_path: Path) -> None:
    root = tmp_path / "task"
    data, observable = _base_package(root, rows="bin_low,bin_high,flux,stat_error,syst_error\n1,2,10,0.2,0.5\n")
    _attach_hep_contract(data, observable)
    provenance = json.loads((data / "source_provenance.json").read_text(encoding="utf-8"))
    provenance["files"][0]["sha256"] = "0" * 64
    _write_json(data / "source_provenance.json", provenance)

    codes = {issue.code for issue in CONTRACT.validate(root).errors}

    assert "hep_provenance_hash_mismatch" in codes


def test_hep_evaluator_schema_is_required_and_hidden(tmp_path: Path) -> None:
    root = tmp_path / "task"
    data, observable = _base_package(root, rows="bin_low,bin_high,flux,stat_error,syst_error\n1,2,10,0.2,0.5\n")
    _attach_hep_contract(data, observable)
    (root / "target_study" / "evaluator" / "schema.json").unlink()

    result = CONTRACT.validate(root)
    codes = {issue.code for issue in result.errors}
    public = tmp_path / "public"
    CONTRACT.export_public(root, public)

    assert "hep_evaluator_schema_missing" in codes
    assert not (public / "target_study").exists()


def test_hep_task_plan_rejects_unsupported_primary_type(tmp_path: Path) -> None:
    root = tmp_path / "task"
    data, observable = _base_package(root, rows="bin_low,bin_high,flux,stat_error,syst_error\n1,2,10,0.2,0.5\n")
    _attach_hep_contract(data, observable)
    task_info_path = root / "task_info.json"
    task_info = json.loads(task_info_path.read_text(encoding="utf-8"))
    task_info["hep_task"]["primary_task_type"] = "invented_analysis"
    _write_json(task_info_path, task_info)

    codes = {issue.code for issue in CONTRACT.validate(root).errors}

    assert "hep_task_type" in codes


def test_hep_evaluator_rejects_unsafe_output_path(tmp_path: Path) -> None:
    root = tmp_path / "task"
    data, observable = _base_package(root, rows="bin_low,bin_high,flux,stat_error,syst_error\n1,2,10,0.2,0.5\n")
    _attach_hep_contract(data, observable)
    schema_path = root / "target_study" / "evaluator" / "schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    schema["required_outputs"][0]["path"] = "../target_study/paper.pdf"
    _write_json(schema_path, schema)

    codes = {issue.code for issue in CONTRACT.validate(root).errors}

    assert "hep_evaluator_output_path" in codes


def test_hep_evaluator_scores_correct_solver_output(tmp_path: Path) -> None:
    root = tmp_path / "task"
    data, observable = _base_package(root, rows="bin_low,bin_high,flux,stat_error,syst_error\n1,2,10,0.2,0.5\n")
    _attach_hep_contract(data, observable)
    solver = tmp_path / "solver"
    solver.mkdir()
    _write_json(solver / "fit_parameters.json", {"slope": -2.65})

    result = HEP_EVALUATOR.evaluate(root, solver)

    assert result.passed
    assert result.score == 1.0
    assert all(check.passed for check in result.checks)


def test_hep_evaluator_rejects_missing_solver_output(tmp_path: Path) -> None:
    root = tmp_path / "task"
    data, observable = _base_package(root, rows="bin_low,bin_high,flux,stat_error,syst_error\n1,2,10,0.2,0.5\n")
    _attach_hep_contract(data, observable)
    solver = tmp_path / "solver"
    solver.mkdir()

    result = HEP_EVALUATOR.evaluate(root, solver)

    assert not result.passed
    assert result.score == 0.0
    assert any(not check.passed for check in result.checks)


def test_hep_evaluator_rejects_numeric_scientific_error(tmp_path: Path) -> None:
    root = tmp_path / "task"
    data, observable = _base_package(root, rows="bin_low,bin_high,flux,stat_error,syst_error\n1,2,10,0.2,0.5\n")
    _attach_hep_contract(data, observable)
    solver = tmp_path / "solver"
    solver.mkdir()
    _write_json(solver / "fit_parameters.json", {"slope": -1.2})

    result = HEP_EVALUATOR.evaluate(root, solver)

    assert not result.passed
    assert result.score < 1.0
    assert any(check.name == "numeric:slope" and not check.passed for check in result.checks)


def test_hep_score_command_writes_machine_readable_report(tmp_path: Path, capsys) -> None:
    root = tmp_path / "task"
    data, observable = _base_package(root, rows="bin_low,bin_high,flux,stat_error,syst_error\n1,2,10,0.2,0.5\n")
    _attach_hep_contract(data, observable)
    solver = tmp_path / "solver"
    solver.mkdir()
    _write_json(solver / "fit_parameters.json", {"slope": -2.65})
    report = tmp_path / "evaluation.json"

    exit_code = main([
        "hep-score",
        "--task-root", str(root),
        "--solver-root", str(solver),
        "--output", str(report),
    ])

    assert exit_code == 0
    assert json.loads(report.read_text(encoding="utf-8"))["score"] == 1.0
    assert json.loads(capsys.readouterr().out)["passed"] is True


def _attach_root_contract(data: Path, root_file: Path, metadata: dict[str, object]) -> None:
    _write_json(data / f"{root_file.stem}.metadata.json", metadata)
    _write_json(
        data / "source_provenance.json",
        {
            "schema_version": "researchfactory.hep_source_provenance.v1",
            "files": [
                {
                    "path": root_file.name,
                    "sha256": hashlib.sha256(root_file.read_bytes()).hexdigest(),
                    "source_url": f"https://example.invalid/ams/{root_file.name}",
                    "source_type": "supplementary_measurement",
                }
            ],
        },
    )
    _write_json(
        data.parent / "task_info.json",
        {
            "task": "Analyze the supplied CERN ROOT dataset and report fitted parameters.",
            "hep_data_contract": "v1",
            "hep_task": {
                "primary_task_type": "spectrum_fit",
                "secondary_task_types": [],
                "observable": str(metadata["observable"]),
                "independent_variable": "rigidity_GV",
                "required_inputs": [root_file.name],
                "required_outputs": ["fit_parameters"],
                "difficulty": "applied",
            },
            "data": [
                {
                    "name": root_file.name,
                    "path": f"./data/{root_file.name}",
                    "type": "measurement_data",
                    "metadata": f"./data/{root_file.stem}.metadata.json",
                    "provenance": "./data/source_provenance.json",
                }
            ],
        },
    )
    evaluator = data.parent / "target_study" / "evaluator"
    evaluator.mkdir(exist_ok=True)
    _write_json(
        evaluator / "schema.json",
        {
            "schema_version": "researchfactory.hep_evaluator.v1",
            "required_outputs": [
                {
                    "path": "fit_parameters.json",
                    "format": "json",
                    "description": "Fitted parameters.",
                    "required_keys": ["slope"],
                }
            ],
            "numeric_checks": [
                {
                    "name": "slope",
                    "output": "fit_parameters.json",
                    "json_pointer": "/slope",
                    "reference": "ref_slope",
                    "abs_tolerance": 0.1,
                }
            ],
        },
    )
    _write_json(
        evaluator / "reference.json",
        {
            "schema_version": "researchfactory.hep_evaluator_reference.v1",
            "values": {"ref_slope": -2.7},
        },
    )


def test_valid_hep_root_ttree_measurement_passes(tmp_path: Path) -> None:
    root = tmp_path / "task"
    data, csv_file = _base_package(root, rows="bin_low,bin_high,flux,stat_error,syst_error\n1,2,10,0.2,0.5\n")
    csv_file.unlink()
    root_path = data / "observable.root"
    with uproot.recreate(root_path) as handle:
        handle["measurements"] = {
            "bin_low": np.array([1.0, 2.0, 4.0], dtype=np.float64),
            "bin_high": np.array([2.0, 4.0, 8.0], dtype=np.float64),
            "flux": np.array([10.5, 5.2, 1.9], dtype=np.float64),
            "stat_error": np.array([0.2, 0.15, 0.08], dtype=np.float64),
            "syst_error": np.array([0.4, 0.25, 0.11], dtype=np.float64),
        }
    metadata = _valid_metadata()
    metadata["root_object"] = "measurements"
    _attach_root_contract(data, root_path, metadata)

    result = CONTRACT.validate(root)

    assert result.ok, [issue.message for issue in result.errors]


def test_valid_hep_root_th1_histograms_pass(tmp_path: Path) -> None:
    root = tmp_path / "task"
    data, csv_file = _base_package(root, rows="bin_low,bin_high,flux,stat_error,syst_error\n1,2,10,0.2,0.5\n")
    csv_file.unlink()
    root_path = data / "spectrum.root"
    edges = np.array([1.0, 2.0, 5.0, 10.0], dtype=np.float64)
    with uproot.recreate(root_path) as handle:
        handle["h_flux"] = (np.array([20.0, 9.5, 3.1], dtype=np.float64), edges)
        handle["h_stat"] = (np.array([0.5, 0.3, 0.12], dtype=np.float64), edges)
        handle["h_sys"] = (np.array([0.8, 0.4, 0.18], dtype=np.float64), edges)
    metadata = _valid_metadata()
    metadata["root_object"] = "h_flux"
    metadata["value"] = {
        "name": "flux",
        "unit": "m^-2 s^-1 sr^-1 GV^-1",
        "column": "h_flux",
        "quantity_type": "differential",
    }
    metadata["uncertainties"] = [
        {"name": "statistical", "column": "h_stat", "unit": "same_as_value"},
        {"name": "systematic_total", "column": "h_sys", "unit": "same_as_value"},
    ]
    _attach_root_contract(data, root_path, metadata)

    result = CONTRACT.validate(root)

    assert result.ok, [issue.message for issue in result.errors]


def test_valid_hep_root_event_level_ttree_passes(tmp_path: Path) -> None:
    root = tmp_path / "task"
    data, csv_file = _base_package(root, rows="bin_low,bin_high,flux,stat_error,syst_error\n1,2,10,0.2,0.5\n")
    csv_file.unlink()
    root_path = data / "events.root"
    with uproot.recreate(root_path) as handle:
        handle["Events"] = {
            "rigidity": np.array([12.4, 18.9, 45.2, 63.1], dtype=np.float64),
            "weight": np.array([1.0, 0.98, 1.02, 0.95], dtype=np.float64),
        }
    metadata = {
        "schema_version": "researchfactory.hep_data_metadata.v1",
        "root_object": "Events",
        "observable": "selected_events",
        "independent_variable": {
            "name": "rigidity",
            "unit": "GV",
            "binning": "unbinned",
            "columns": {"center": "rigidity"},
        },
        "value": {
            "name": "event_weight",
            "unit": "count",
            "column": "weight",
            "quantity_type": "event_level",
        },
        "uncertainties": [],
        "correlations": {"available": False, "assumption": "independent Poisson events"},
        "missing_value_policy": "null_is_missing",
        "positive_value_required_for_log_fit": False,
    }
    _attach_root_contract(data, root_path, metadata)

    result = CONTRACT.validate(root)

    assert result.ok, [issue.message for issue in result.errors]


def test_corrupted_root_file_fails_fast(tmp_path: Path) -> None:
    root = tmp_path / "task"
    data, csv_file = _base_package(root, rows="bin_low,bin_high,flux,stat_error,syst_error\n1,2,10,0.2,0.5\n")
    csv_file.unlink()
    bad_root = data / "corrupted.root"
    bad_root.write_bytes(b"not a valid cern root binary")
    _attach_root_contract(data, bad_root, _valid_metadata())

    codes = {issue.code for issue in CONTRACT.validate(root).errors}

    assert "hep_root_parse" in codes


def test_real_cached_ams02_tgraph_root_passes_contract(tmp_path: Path) -> None:
    import shutil

    cached = (
        Path(__file__).resolve().parents[3]
        / ".cache/researchfactory-mineru-rebuild-20261118/v2/papers/sources/fe8cb380171ef68dec8d.root"
    )
    if not cached.is_file():
        return
    root = tmp_path / "task"
    data, csv_file = _base_package(root, rows="bin_low,bin_high,flux,stat_error,syst_error\n1,2,10,0.2,0.5\n")
    csv_file.unlink()
    staged_root = data / "tables-smi-smxxi.root"
    shutil.copy2(cached, staged_root)
    metadata = {
        "schema_version": "researchfactory.hep_data_metadata.v1",
        "observable": "he4_flux_time_series",
        "independent_variable": {
            "name": "rigidity",
            "unit": "GV",
            "binning": "bin_edges",
            "group_by": ["column0"],
            "columns": {"low": "column1", "high": "column2"},
        },
        "value": {
            "name": "he4_flux",
            "unit": "m^-2 sr^-1 s^-1 GV^-1",
            "column": "column3",
            "quantity_type": "differential",
        },
        "uncertainties": [
            {"name": "statistical", "column": "column4", "unit": "m^-2 sr^-1 s^-1 GV^-1"},
            {"name": "systematic_total", "column": "column5", "unit": "m^-2 sr^-1 s^-1 GV^-1"},
        ],
        "correlations": {"available": False, "assumption": "diagonal per Bartels rotation"},
        "missing_value_policy": "null_is_missing",
        "positive_value_required_for_log_fit": True,
    }
    _attach_root_contract(data, staged_root, metadata)

    result = CONTRACT.validate(root)

    assert result.ok, [issue.message for issue in result.errors]
