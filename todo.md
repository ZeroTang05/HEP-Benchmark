# TODO

## 2026-12-01

### 1. 整理 v0.2 Benchmark（本周交付 AI Lab）

- [X] 从现有题库中筛选 20–30 道**高难度**任务，确保全部 8 个科研能力维度均有覆盖，本周交付到 AI Lab。

### 2. 优化任务生成与题面设计

- [X] **精简 `task_info.json` 题面，考察端到端解题能力**：
  - 典型案例：`runs/20261124-184841-ams02-full-review/doi_10.1016_j.physrep.2020.09.003--10d8c32efa5f--electron-spectral-hardening/task/task_info.json` 直接给出了逐步操作清单（选库、筛选后精确条数、误差公式、自由参数清单）及统计学局限结论。
  - **保留（实验口径与输出契约）**：核心物理问题、输入数据路径、单看数据无法推导的实验约定（指定对比的模型形式、拟合区间、论文表注中的 1% 相关系统误差事实）、输出文件名与字段要求（schema）。
  - **移除（解题过程与评分点剧透）**：`1. 2. 3...` 逐步实现清单、具体工具/库指定、误差合成显式算式与中间样本数、直接对应 checklist 评分点的统计学局限提示。
  - **落地动作**：
    - [X] 更新出题规范（`sources/ResearchFactory/researchfactory/taskgen/tasks/researchclawbench/SKILL.md`、`hep_task_builder.md`、`hep_research_playbook.md`、`hep_protocol.md`）与审校提示词（`reviewer_SKILL.md`），明确只给实验口径与输出契约，禁止给出逐步解题流程和结论剧透。
    - [X] 以 `electron-spectral-hardening` 为样板改写精简版题面，验证 solver 在无步骤提示下可端到端求解且数值校验稳定（`runs/20261203-001000-todo-verification/electron-hardening-concise-pilot/` 实测 `deterministic_score=1.0`、`rubric_score=1.0`）。
    - [X] 使用新版出题与审校规范，全量重跑 AMS-02 31 篇论文的 `taskgen + review` 环节（`runs/20261204-132000-ams02-gpt62-taskgen/`：31/31 篇生成 119 道任务，119/119 全部通过独立审校，高风险题面泄露与缺失核心门控全部 `0/119`，数据分析题 `67/67` 100% 绑定实质性 `tool_use`）。
- [X] **理顺能力维度覆盖逻辑，解决 `tool_use` 和 `knowledge_understanding` 覆盖偏低的问题**：
  - **`tool_use`（工具使用，原题库仅 17 题 / 18.1%，而 `data_analysis` 有 74 题）**：
    - 现状根因：单条评分项只能打 1 个能力标签（`hep_protocol.md` 互斥约束），且每个数值检查只能计分一次，导致绝大多数数据分析题把分全部打给了 `data_analysis`（74 题中有 58 题未标 `tool_use`）；少数标了 `tool_use` 的题里还存在“检查 `results.json` 格式/是否用 `pandas` 读表”这类凑数项（导致 Sage-A1.5 在该维度均分虚高至 93.3%）。
    - 已落地：在 `hep_protocol.md`、`hep_research_playbook.md`、`hep_task_builder.md`、`reviewer_SKILL.md` 明确 `tool_use` 实质化标准，禁止 JSON 格式/库导入凑数项，并在单篇 `taskgen -> review` 试跑中验证生效。
  - **`knowledge_understanding`（知识理解，原题库仅 21 题 / 22.3%）**：
    - 现状根因：规划器将 `knowledge_understanding` 集中在少数孤立的 `framing`（问题界定）或背景 QA 题中；而在任务规划、假设生成、测量分析等主任务里，物理概念、适用区间理由和数据约定直接写死在题面 `public_context` 里，没有留给 solver 判断，因此 checklist 未计入 `knowledge_understanding`。
    - 已落地：要求将 `knowledge_understanding` 作为前置关键决策嵌入主任务并在 checklist 显式计分，已在样板题与新版 `taskgen -> review` 试跑中验证。

### 3. 优化评估方式、LLM Judge 严谨性与轨迹统计

- [X] **【高优先级】修复 LLM Judge（大模型科学评审）打分失真与宽严偏差（从 `taskgen` 和 `judge` 双端优化）**：
  - **已暴露的严重问题**：
    - 数学自相矛盾未扣分：谱形模型题（`helium-spectral-model`）中，答卷将两条关键系数相差一倍的公式错写成等价形式，评审在文字理由中指出了矛盾，公式项依然给了满分。
    - 结论方向写反仍拿高分：模型截断检验题（`cutoff-model`）中，答卷正文将统计检验结论完全写反，评审虽将总评标为“需要复核”，整题总分仍高达 93 分。
    - 题面粒度引发的偷懒得分：背景文献题（`positron-framing`）评分要求逐个历史实验列出测量范围，公开题面仅提示总体区间，解题智能体将同一区间复制填入六个字段即拿到该项满分。
  - **`taskgen` 端改进动作**：
    - [X] 对齐题面要求粒度与评分标准（已更新 `reviewer_SKILL.md` 与 `hep_research_playbook.md` 审校规则）。
    - [X] 优化权重与关键项门控（`hep_rubric.py` 支持 `"critical": true`，`hep_judge.py` 对核心项失败执行 `0.5` 分上限封顶并记录 `critical_failed` 与 `raw_rubric_score`）。
    - [X] 扩大确定性校验覆盖（`hep_evaluator.py` 新增 `consistency_checks` 与 `distinct_value_checks`，`hep_rubric.py` 支持直接引用）。
  - **`judge` 端改进动作（`hep_judge.py`）**：
    - [X] 强制“判词与打分一致”：更新 Judge 提示词，要求存在实质性数学矛盾、结论反转或复制占位时强制判 `passed: false`（实测 `helium-spectral-model` 由 `1.0/accepted` 纠偏为 `0.50/needs_review`、`model_form=false`）。
    - [X] 修复总评状态与总分脱节：核心门控项失败封顶得分并在 `hep_batch_report.py` 阻断 `fully_accepted`（实测 `cutoff-model` 由 `0.93/needs_review` 纠偏为 `0.50/rejected`）。
    - [X] 建立判词-打分冲突自检：实现 `audit_judgement`，历史 89 份评审回扫精准捕获 8 份异常（完整命中上述 3 个典型案例）。
- [X] **复盘高分维度的评估方式**：已升级 `task_planning`、`tool_use`、`data_analysis` 评估标准（去除形式化凑数项、下沉确定性一致检查、配套自动工具调用成功率指标），并通过精简样板题与新版生成试跑验证。
- [X] **调研并统计解题过程中的重规划（replanning）次数**：
  - [X] 已对 89 题真实轨迹完成调研统计（`scripts/analyze_solver_traces.py --counts-only`）：76/89 题（85.4%）含显式 `todo_write` 规划调用（270 次调用、258 次成功，其中 36 次发生计划内容/顺序变更）。
  - [X] 已修复轨迹变化排序校验并用 `Sage-A1.5` 跑通 3 题离线 LLM 重规划标注试跑（检出 2 题先于分析规划、1 次实质科学重规划 `substantive_replans=1`；产物见 `runs/20261203-001000-todo-verification/trace-analysis-pilot/report.json`）。

## 2026-12-03

- [X] **新增轨迹工具调用统计脚本，并在 Judge 阶段自动执行**：
  - 已实现 `hep_trace_metrics.py` 与独立 CLI 脚本 `scripts/tool_call_metrics.py`，解析未截断事件流并同时区分 `harness_error` 与 `bash` 非零 `[exit code: N]`（89 题实测 5,277 次调用，微平均成功率 84.86%）。
  - 已集成到 `hep_judge.py`、`hep_assessment.py`、`hep_batch_report.py` 与 `hep-judge` CLI，在 Judge 阶段自动计算并写入 `judge_result.json` 的 `tool_call_metrics` 与 `batch_report.json` 的 `tool_call_summary`，已在真实 Judge 重判与端到端样板实测中验证通过。

## 2026-12-06

- [X] **实现可配置三层递进式 Reviewer（L0 确定性快检 → L1 初筛分诊 → L2 按需深审），并完成全量 119 题审校收官**：
  - 所有阶段模型、推理强度、超时与端点均可通过 CLI / 环境变量 / 配置独立切换（零硬编码）；内置代码级安全守卫与两阶段轨迹隔离，全量 `pytest` 92 passed。
  - 在剩余 59 题大规模实战中（`gpt-6.1-terra (medium)` 初筛 → `gpt-6.2-sol (high)` 深审，`--jobs 2`），59/59 全部一次通过，直接省去 **38/59（64.4%）** 的高阶大模型深审调用（`22 pass + 16 minor_fix + 21 escalate`），平均单题耗时由 `420.8s` 降至 `255.9s`。
