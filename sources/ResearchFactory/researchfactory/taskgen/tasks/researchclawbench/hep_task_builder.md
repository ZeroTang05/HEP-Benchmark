# Build one planned HEP benchmark task

Use the assigned entry to build a self-contained public question and its
private evaluation. Keep its question, chosen scope, decisive output, and named
`decision_checks` aligned. Edit only this working directory's `task/` package.
Read `../../_protocol/hep_protocol.md` for the contract. Keep exploratory
scripts outside the package and remove them when complete.

## Public task

Use the entry's `public_context` and verify it against the real sources. Give
the Solver the background, physical constraints, experimental conventions that
cannot be deduced from the raw files alone, and the output contract needed to
reach an independently verifiable decision. Keep the prompt concise and end-to-end:
do not write a numbered step-by-step coding walkthrough, prescribe libraries such
as `pandas` or `csv`, reveal exact post-filter row counts, spell out standard
uncertainty-combination formulas, or state the exact statistical limitation or
conclusion that the rubric evaluates. Summarize only the facts that precede the
choice, and keep the granularity of public instructions aligned with every item
in the scoring rubric.

When `knowledge_understanding` is assessed alongside planning, hypothesis
generation, or data analysis, turn it into a consequential prerequisite
decision grounded in `related_work/` or data metadata (for example, identifying
the physical regime, experimental convention, or nuisance effect that governs
downstream model or bin selection) so an error directly affects the analysis.
A purely qualitative task may keep `data: []` with the real scientific context
in the task description and the supporting literature in `related_work/`.

When calculation needs measurements, use the actual files named in the plan
from `../../_paper_cache/`. Check its `index.json`: when official `.root` files
are available, use the `mcp__root__*` tools (including PyROOT `run_root_code` /
`run_rdataframe`) to inspect and process them, stage `.root` data directly under
`task/data/*.root` (removing only answer-leaking objects/branches via PyROOT
when required, never pre-converting `.root` inputs to `.csv`), and compute your
hidden reference values from the staged `.root` inputs; when only official CSVs
exist, use pandas or Python's `csv` module and preserve units and uncertainties.
Do not prescribe specific libraries (`pandas`, `uproot`, `pyroot`, `csv`) in the
public `task_info.json` prompt—only describe the staged file path, ROOT object
or column semantics that cannot be guessed, physical conventions, and required
outputs. Search for relevant prior work and save a useful open
PDF with `add_related_pdf`, or reuse a matching cached candidate. Record the
sources and their purposes in `task/related_work/references.json`. Check that
neither the context nor a supporting document gives away the assessed decision
or result. Keep the shared cache and target study private. Use the existing
environment.

## Private evaluation

Use `evidence` to ground the v4 rubric (`researchfactory.hep_checklist.v4`) in the paper. For open responses, write
the essential scientific criteria, the reasoning that would satisfy them, and
any relevant limitations or acceptable alternatives. Require the author's
specific choice when reconstructing that choice is the stated question.
Use the exact names in `decision_checks`, including capitalization. For
`judge:<id>`, use that rubric ID with `"check": "judge"`. When scoring
calculations, run the hidden reference script on the public inputs and verify
bin counts, fit settings and reference values. Use separate public field names
and private reference keys. Move deterministic cross-field relations (such as
non-negative chi-squared values or `delta_chi2 = chi2_single - chi2_two_region`)
and non-duplicate field requirements into `schema.json` `consistency_checks`
and `distinct_value_checks` whenever applicable.

Give the promised capabilities decoupled, atomic individual scoring criteria:
- Keep every `"check": "judge"` scoring item strictly **atomic** (1 single observable point,
  at most 95 words, never bundling multiple distinct sub-requirements into one binary item,
  and never carrying `"critical"`). Total `rubric_score` is purely the additive sum of all
  atomic item weights.
- Define 1–5 top-level `critical_gates` (`category`: `"theory"`, `"steps"`, or `"method"`)
  that check from the execution trace and final deliverables whether the Solver's **final
  converged key theory, key steps, and key methodology** contain a fundamental error
  (explicitly forgiving self-corrected exploratory tries); failed gates flag
  `needs_manual_review` without capping or altering the score.
- Use `"evidence": "trace"` when the evidence is an observable action or its
  timing, such as proposing a task-specific plan or prediction before running
  the relevant calculation or test.
- Assess `tool_use` through substantive scientific execution and verification
  (such as running scientific analysis/fitting routines, checking convergence,
  residuals, or independent cross-checks), never through routine JSON parsing
  or checking which CSV library was imported.
- Give the Solver enough information to know what to submit without leaking the
  steps or conclusions being scored.

Run `python -m researchfactory.taskgen.tasks.researchclawbench.validate_package --task-root task`
and your hidden reference script. Whenever any script or validator reports an
error, treat it as a rework signal rather than a stopping point: read the exact
diagnostics, cross-check `../../task_series.json` for exact `decision_checks`
names and `capabilities`, fix the real root cause in `task/`, and rerun until
the validator reports `"valid": true` with zero errors. Only conclude once all
checks pass.
