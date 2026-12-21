# HEP package protocol

Read `_paper_cache/README.md` and `_paper_cache/index.json` first. When official
`.root` measurement or event files are listed there, prioritize building tasks
with native CERN ROOT inputs (`task/data/*.root`) using the pre-mounted
`mcp__root__*` MCP tools (including `inspect_file`, `list_branches`,
`read_branches`, and native PyROOT `run_root_code`, `run_rdataframe`,
`run_root_macro`). Keep Solver-visible data in `.root` format (`TTree`, `TH1`,
or `TGraph` objects; strip only answer-leaking derived branches/objects via
PyROOT when a question asks the Solver to derive them) and never flatten a
`.root` task input down to CSV. When only official raw CSVs are available, parse
them with `pandas.read_csv` or Python's `csv` module, strip surrounding
whitespace from headers, and keep numeric values and uncertainties. Use
extracted PDF tables and page images for cross-checking. Do not transcribe PDF
tables or create regular-expression parsers when an official `.root` or `.csv`
file is present.

## Exact measurement metadata shape

Adapt column names and units to the real source. The field is `schema_version`.
This is a structure example, not a measurement table:

```json
{
  "schema_version": "researchfactory.hep_data_metadata.v1",
  "observable": "particle_flux",
  "independent_variable": {
    "name": "rigidity",
    "unit": "GV",
    "binning": "bin_edges",
    "columns": {"low": "R_min", "high": "R_max"}
  },
  "value": {
    "name": "flux",
    "unit": "m^-2 sr^-1 s^-1 GV^-1",
    "column": "flux",
    "quantity_type": "differential"
  },
  "uncertainties": [
    {"name": "statistical", "column": "stat", "unit": "m^-2 sr^-1 s^-1 GV^-1"},
    {"name": "systematic_total", "column": "sys", "unit": "m^-2 sr^-1 s^-1 GV^-1"}
  ],
  "correlations": {
    "available": false,
    "assumption": "State the actual justified assumption and its limitations."
  },
  "missing_value_policy": "blank_is_missing",
  "positive_value_required_for_log_fit": true
}
```

`bin_centers` uses `columns: {"center": "actual_column"}` instead of low/high.
When a raw table repeats the binned axis for separate observation windows or
categories, add `group_by` inside `independent_variable` with the exact
column names identifying that group, e.g. `["begin date", "end date"]`.
Bins must remain ordered and non-overlapping within each group. To match
two tables, use the window columns and both bin edges as join keys.
The other supported missing-value policy is `null_is_missing`.
For `.root` files under `task/data/`, `hep_data_metadata.v1` supports optional
`"root_object"` naming the target `TTree`, `TH1`, or `TGraph` inside the ROOT
file:
- Binned `.root` data (`value.quantity_type: "differential"`): works with a
  `TTree` (branch names as columns), a multi-`TGraph` column collection (each
  `TGraph` key as a column of `fY` values), a single `TGraphErrors` /
  `TGraphAsymmErrors` (`fX`, `fY`, `bin_low`, `bin_high`, `fEY`, `fEYlow`,
  `fEYhigh`), or `TH1` histograms (`bin_low`, `bin_high`, `bin_center`,
  `<hist_name>`, `<hist_name>_err`).
- Unbinned event-level `.root` trees (`value.quantity_type: "event_level"`):
  set `"root_object"` to the `TTree` name, `independent_variable.binning` to
  `"unbinned"` (or `"bin_edges"` / `"bin_centers"`), and `"uncertainties": []`
  when statistical errors come from event counts.
Do not invent bin-to-bin or cross-species covariance. State an approximation
explicitly when the released tables do not provide it.

## Exact provenance shape

```json
{
  "schema_version": "researchfactory.hep_source_provenance.v1",
  "files": [
    {
      "path": "observable.csv",
      "sha256": "REPLACE_WITH_SHA256_OF_THE_ACTUAL_STAGED_CSV",
      "source_url": "REPLACE_WITH_THE_OFFICIAL_MEASUREMENT_SOURCE_URL",
      "source_type": "supplementary_measurement"
    }
  ]
}
```

Keep transformation details and raw-source hashes as extra provenance fields
when useful. Attach metadata and provenance paths to the corresponding entry
in `task_info.json` `data[]`. A sidecar is attached metadata; it does not need
its own measurement-data entry.

## Hidden evaluator

Write `task/target_study/evaluator/schema.json` and `reference.json`.
The schema uses `researchfactory.hep_evaluator.v1`. `required_outputs` is a list
of objects with `path`, `format`, and `description`. Supported formats are
`json`, `csv`, `figure`, and `text`. Output paths are relative to the Solver's
solution directory. Each `numeric_checks` entry has `name`, `output`, `json_pointer`, `reference`,
and nonnegative `abs_tolerance`.
When deterministic self-consistency or anti-placeholder rules apply, declare
them in `schema.json` using optional `consistency_checks` (with `name`,
`output`, `op` in `diff`/`sum`/`ratio`/`non_negative`/`gt`/`lt`/`ge`/`le`,
`lhs`, and the required operands) and `distinct_value_checks` (with `name`,
`output`, `json_pointers`, and `min_distinct >= 2`).
The reference uses `researchfactory.hep_evaluator_reference.v1` with a numeric
`values` mapping. Compute the declared numerical values with executable scientific
analysis over the actual public inputs. Keep the script inside the evaluator
directory, using an allowed name such as `numeric_checks.py`.
For a dedicated qualitative task, use an empty `numeric_checks` list and empty
`values` mapping. Score the decisive deliverable with a named v3 Judge item,
using real scientific material as input. Keep any qualitative scoring anchors
or accepted evidence in the hidden criterion.
When that task needs background and constraints rather than measurement files,
put the real context in `task_info.json`, declare `data: []`, and keep the
empty `data/` directory. Supply relevant prior work in `related_work/`.
Use `research_framing`, `hypothesis_generation`, or `analysis_design` as
`hep_task.primary_task_type` when it describes the primary scientific operation.

The public task must specify the output filenames, JSON field names and units,
while reference values and internal reference keys stay hidden. Use different
internal reference keys from public output-field names so source/reference
identifiers remain separate. Required plots must be real plots from the data.

## Related work

Search for prior work specific to your question. Use `web_search` and prefer
open copies from arXiv, the experiment, or the publisher. You can reuse a
matching cached candidate. For a new PDF, use `add_related_pdf` with its direct
HTTPS URL and a local filename ending in `.pdf`. Use the returned SHA-256.
Keep at least one useful, readable PDF from no later than the target year.
The target study and its preprint stay private. Exclude references that reproduce the
answer to the assigned calculation. Describe how each reference supports the
question without quoting the expected result. In `task/related_work/`, keep
only the selected PDFs and a `references.json` of this shape:

```json
{
  "search_queries": ["search terms actually used"],
  "papers": [
    {"file": "prior-paper.pdf", "title": "Published title", "year": 2014,
     "identifier": "doi:... or arxiv:...", "url": "https://...",
     "sha256": "file digest", "use": "Which convention or comparison this paper supports"}
  ]
}
```

## Two-level scoring checklist

Write `task/target_study/checklist.json` as an object. A group's `weight` is
the sum of its items' weights. All group weights sum to 1. Each item weight
is a fraction of the entire score. For example, 0.20 earns 20 points out of
100. Use unique lowercase IDs for groups and items. Example for a task with one fitted number:

```json
{
  "schema_version": "researchfactory.hep_checklist.v4",
  "groups": [
    {"id": "results", "title": "Fit results", "weight": 0.75, "items": [
      {"id": "slope", "criterion": "Report the signed fitted slope within tolerance.",
       "weight": 0.75, "check": "numeric:signed_slope", "capability": "data_analysis"}
    ]},
    {"id": "method", "title": "Fit procedure", "weight": 0.25, "items": [
      {"id": "initial_plan", "criterion": "Before the first fit, identify the inputs, the fitting steps and a check of fit quality.",
       "weight": 0.15, "check": "judge", "capability": "task_planning", "evidence": "trace"},
      {"id": "limitations", "criterion": "Explain the effect of assuming independent bins.",
       "weight": 0.10, "check": "judge", "output": "report.md", "capability": "physical_consistency"}
    ]}
  ],
  "critical_gates": [
    {"id": "gate_power_law_method", "category": "method", "output": "report.md",
     "criterion": "In the final converged fitting code that produced the submitted slope, fit the log-rigidity linear model over the declared bins using total uncertainties rather than unweighted point differences. Ignore earlier exploratory tries that the solver self-corrected."}
  ]
}
```

Use `numeric:<name>` for each numerical check in `schema.json` exactly once.
Deterministic checks in `consistency_checks` and `distinct_value_checks` may
likewise be referenced as `consistency:<name>` or `distinct:<name>` at most
once. Use `required_output:<path>` only when file presence and readability
deserve points. Use `judge` for atomic checks needing scientific reading (1–2
sentences, at most 95 words, testing **one single observable requirement** so
the task's `rubric_score` is purely the additive sum of all atomic items), with
`output` set to one required Solver file. Never place `"critical"` on scored
`groups[].items[]`. Instead, declare 1–6 decoupled top-level `critical_gates`
(`category` in `"theory"`, `"steps"`, or `"method"`) that inspect the Solver's
**final converged theory, key analytical steps, and key methodology** from the
execution trajectory and final deliverables (ignoring self-corrected earlier
attempts); failing a critical gate flags `needs_manual_review` as an
independent diagnostic indicator without capping or altering `rubric_score`. For
observable prior-timing process evidence on a scored item, use `"evidence": "trace"`
on a Judge item. Leave `output` off for a trace-only item, or name a required
file when both sources are necessary. Ask for the required deliverable in the
public task without giving away step-by-step instructions or the exact
conclusion being scored. Give separate atomic items to separate fit parameters,
equations, uncertainty limitations, or plot properties. Avoid duplicate credit
for results from the same check. Use scientific quantities and explicit evidence
in criteria. Keep reference answers in the evaluator and leave
`package_contract.json` in place.

An item has at most one `capability`, while a task can assess multiple:

| ID | Observable evidence |
| --- | --- |
| `knowledge_understanding` | Applies relevant literature, physical definitions, figures, or data conventions to make a consequential prerequisite decision for the task. |
| `task_planning` | Before starting analysis, identifies needed inputs, orders task-specific analytical steps, and defines concrete validation checks (not merely repeating prompt steps). |
| `hypothesis_generation` | States a testable prediction and concrete falsifying observations before running the test. |
| `analysis_design` | Chooses and justifies a method or control, and tests the consequence when appropriate. |
| `tool_use` | Substantively executes scientific computation/fitting tools, inspects convergence/residuals or reproduces an independent verification check (never mere file-parsing or JSON-key presence). |
| `model_invocation` | Selects, configures, and actually applies a relevant model, then interprets its output. |
| `physical_consistency` | Applies units, physical assumptions, uncertainty limits, mathematical self-consistency, or independent consistency checks. |
| `data_analysis` | Produces correct transformations, measurements, comparisons, or visualizations from real data. |

Tag substantive evidence. Leave routine file-presence, JSON-syntax, and
library-import items untagged. For trace criteria, identify which statement or
tool action must happen before which result. Require scientific adequacy, not a
count of attempts or mentions.

## Validation before completion

Run this command with the native Shell tool after building or repairing:

```bash
python -m researchfactory.taskgen.tasks.researchclawbench.validate_package --task-root task
```

Read every error reported by the validator or reference scripts, repair the
actual package, and iterate until this command exits with status 0 (`"valid": true`).
Treat fixable script, schema, or contract failures as rework items rather than
reasons to abort; report failure only when a required source input is genuinely
missing or an unresolvable scientific contradiction prevents a valid task. Never
fabricate data to make validation pass.
