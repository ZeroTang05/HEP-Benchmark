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

## 2026-12-08

- [ ] **【重点反馈 AI Lab】整理并反馈 `Sage-A1.5` 典型失败案例 `fit-pair-source-cutoff`（供优化后续 Sage 系列模型）**：
  - 全量 119 题实测完成 **118 / 119 Solver + 118 / 118 严格 Judge**；唯一未过题 `doi_10.1103_PhysRevLett.113.121101--b5401136f593--fit-pair-source-cutoff` 的参考脚本仅需 **`0.718s`**，而 `Sage-A1.5` 经 4 轮实测（1800s / 2400s / 5400s / 3600s 独享 CPU，累计 3.3 小时、24.2 万输出 tokens）全部失败（3 次超时 + 1 次单步 `24,576 tokens` 触发 `max-tokens`）。
  - 已沉淀完整面向 AI Lab 的技术诊断档案与四类优化建议：`docs/SAGE_A15_AILAB_FEEDBACK_CASE_ZH.md`，并在 `runs/20261206-172500-ams02-v2-sage-a15-solver/final_analysis_summary.json` 中显式标注 `flagged_cases_for_ailab`。

## 2026-12-09

- [X] **重构 Rubric 原子化解耦计分与轨迹级核心门控核查机制（取消总分封顶，门控独立作为人工核查指标）**：
  - **1. 评分小项彻底原子化解耦，总分直接由全部小项得分相加**：
    - 已升级 `hep_rubric.py`、`hep_evaluator.py`、`hep_judge.py`、`hep_batch_report.py`、`hep_review_precheck.py` 及出题/审校规范至 `researchfactory.hep_checklist.v4`（全量 `pytest` `92 passed`）：计分项禁止携带 `critical`，单条 `judge` 项硬性限制 $\le 95$ 词，单题总分 `rubric_score` 纯粹等于全部小项得分累加和，彻底取消 `0.50` 上限封顶与双口径均分。
    - 已完成全库 **119 / 119** 道已审校题包 `checklist.json` 的 `v4` 原子化拆分并通过 `CONTRACT.validate` 与静态审计（`0` 异常）：全库 `judge` 计分小项由 **529 条（均长 138.2 词）** 拆解为 **1,443 条原子小项（均 12.13 条/题，均长 42.6 词，全库最长仅 64 词）**，总计分项达 **2,264 条**，且 `Sage-A1.5`（118 题）与 `gpt-6.2-sol`（69 题）的 `scores/evaluation.json` 已全部无损刷新（确定性得分零漂移）。
  - **2. 核心门控（`critical_gates`）与分数解耦，独立输出“需人工核查（`needs_manual_review`）”诊断指标**：
    - 全库 119 题共提取 **349 条** 零权重顶层 `critical_gates`（均 `2.93` 条/题：`theory` 关键理论 127 条、`method` 关键方法 124 条、`steps` 关键步骤 98 条），完全独立于总分计算；门控触发时原分照常保留，并独立输出 `needs_manual_review: true` 与 `critical_gate_failed` 明细。
  - **3. 核心门控基于轨迹判定最终采纳方案，兼容模型自我试错修正（self-correction）**：
    - `hep_judge.py` 在存在 `critical_gates` 时强制暂存 `solver_trace.jsonl` 并校验 `critical_gate_results[].event_refs` 轨迹事件编号，明确规定仅核查模型最终收敛并用于产出答案的理论、步骤与方法，忽略早期已自我推翻修正的探索步骤。
    - **3 题 × 双模型（6 份真实答卷与轨迹）端到端验证通过**（试跑验证后中间临时目录已按规范清理）：`positron-source-cutoff-profile` 上 `gpt-6.2-sol` 由旧版 `0.79/0.50 (rejected)` 恢复为真实累加分 `0.9600`（`needs_manual_review=false`），`Sage-A1.5` 由 `0.61/0.50` 释放至 `0.8600`（`needs_manual_review=true`）；`heavy-secondary-shape-hypotheses` 上 `gpt-6.2-sol` 如实获得 `0.8800` 原子累加分，同时因硅→磷核碎裂理论错误精准触发 `needs_manual_review=true`（`gate_spallation_and_spectral_hierarchy`）。

## 2026-12-13

### 1. 接入现成 CERN ROOT 工具链（打通 Builder 出题与 Solver 解题）

- **确定采用的技术栈（全部使用现成开源组件，零自研工具实现）**：
  - **MCP 工具服务端**：直接安装 PyPI 现成包 `root-mcp==0.3.2`（开源仓库 `MohamedElashri/root-mcp`，专为高能物理设计的 MCP［模型上下文协议］服务端），开箱提供文件结构检视、分支读取、直方图统计与拟合、四动量运动学计算，并在检测到 `PyROOT`（CERN ROOT 官方 Python 接口）时自动解锁原生 `run_root_code`、`run_rdataframe`（高性能列式数据帧计算）和 `run_root_macro`（C++ 宏执行）。
  - **底层 ROOT 运行环境**：直接采用 CERN 官方多架构镜像 `rootproject/root`（原生支持本机 Apple Silicon `linux/arm64` 与服务器 `linux/amd64`），免去本机编译安装 ROOT。
  - **框架侧 MCP 客户端**：直接启用当前运行框架内置的 `@deepseek-ai/dsh-mcp-client` 插件（已存在于 `runtime/deepseek-harness/node_modules/@deepseek-ai/dsh-mcp-client`），通过 `stdio`（标准输入输出管道）连接 `root-mcp`，自动将工具注册为 `mcp__root__*`。
- **落地动作**：
  - [X] **构建统一 ROOT 运行镜像**：已基于 `rootproject/root:6.30.02-conda`（`arm64`）与 `rootproject/root:6.30.02-ubuntu22.04`（`amd64`）编写 `runtime/root-sandbox/Dockerfile` 与 `scripts/build_root_sandbox.sh`，构建产出镜像 `hep-root-sandbox:latest`（内置 CERN ROOT `6.30/02` + `PyROOT`、`root-mcp==0.3.2`、`uproot==5.7.7`、Node.js `v24.24.0` 与 `@deepseek-ai/dsh==0.2.2-rc.1`）。
  - [X] **在 DeepSeek Harness 中挂载 `root-mcp`**：已在 `runtime/deepseek-harness/run_task.mjs` 与 `deepseek_harness.py` 中增加 `enable_root_mcp` 配置项，使用 `@deepseek-ai/dsh-mcp-client` 启动 `root-mcp --enable-root`（容器内直启，宿主机无原生 PyROOT 时通过无网络 Docker `stdio` 挂载同路径启动），为 Builder、Reviewer、Solver 及含 `.root` 数据的 Judge 统一开放 `mcp__root__*` 工具集。
  - [X] **升级数据合同以支持 `.root` 公开输入**：已升级 `hep_contract.py`、`hep_review_precheck.py`、`paper_assets.py` 与 `reviewer.py`，使用现成库 `uproot` 校验 `task/data/*.root`（全面覆盖分箱 `TTree`、非分箱事例级 `event_level` `TTree`、`TH1` 直方图、单 `TGraph` 与多列 `TGraph` 集合）与 `.metadata.json`、`source_provenance.json` 一致性。
  - [X] **更新出题、审校与解题提示词规范**：已更新 `hep_protocol.md`、`hep_research_playbook.md`、`hep_task_builder.md`、`SKILL.md`、`reviewer_SKILL.md`、`reviewer_triage_SKILL.md` 与 `hep_assessment.py` 中的 `SOLVER_POLICY`，要求优先使用 `mcp__root__*` / `PyROOT` 处理原始 `.root` 数据并保留原生 `.root` 作为 `task/data/` 公开输入。

### 2. 基于高 Star 开源沙箱平台 OpenSandbox 将 Solver 迁入强隔离沙箱

- **确定采用的技术栈（`opensandbox-group/OpenSandbox`，18.4k Stars，Apache-2.0 协议，零自研沙箱实现）**：
  - **沙箱控制面与 SDK**：直接采用 Linux 基金会 Agentic AI Foundation 旗下的 `OpenSandbox`（PyPI 现成包 `opensandbox==1.3.0` 与 `opensandbox-server==1.3.0`，原生兼容当前项目 `Python 3.10`）。
  - **容器与生产扩展运行时**：本机 macOS 直接使用已安装的 Docker（`29.9.2`）运行第 1 步构建的 `hep-root-sandbox:latest` 镜像；后续迁移至 Linux 服务器集群时，同一套 SDK 代码可直接切换至其内置的 Kubernetes + Firecracker microVM（轻量级微虚拟机，官方实测中位数创建延迟 `65.3 ms`）。
- **落地动作**：
  - [X] **安装 OpenSandbox 现成依赖并初始化本地控制面**：已通过 `uv` 在 `pyproject.toml` 与 `uv.lock` 中锁定 `opensandbox==1.3.0`、`opensandbox-server==1.3.0` 与 `root-mcp==0.3.2`，并在 `hep_opensandbox.py` 中实现进程级按需启动与 `atexit` / `finally` 自动销毁回收。
  - [X] **配置出口网络白名单与密钥保险箱（防作弊 + 防泄密）**：已在 `sources/ResearchFactory/researchfactory/taskgen/agents/hep_opensandbox.py` 中接入 `OpenSandbox` 原生安全组件：
    - **断外网防作弊（`NetworkPolicy`）**：开启 `default_action="deny"` 默认阻断全部外网，仅在 `egress` 白名单放行当前大模型推理域名。
    - **密钥隔离（`Credential Vault` + `CredentialProxyConfig`）**：启用宿主机侧伴生出口代理（Egress Sidecar，`mode = "dns+nft"`），真实大模型 API Key 仅保存在宿主机边车内存并在出境流量动态注入请求头（支持 `bearer` 与 Anthropic `customHeaders`），沙箱容器内部全程无真实密钥。
    - **文件系统与资源配额隔离**：公开输入 `task/` 以内核级只读卷（`read_only=True`）挂载至 `/workspace/task`，`output_contract.json` 以 `0444` 只读写入，`solution/` 与轨迹目录挂载为独立输出卷；宿主机 `target_study/`、`.cache/`、`.env` 对容器完全不可见；任务结束后自动调用 `sandbox.destroy()` 销毁容器。
  - [X] **对接现有评分、轨迹统计与 Judge 管线**：已在 `deepseek_harness.py`、`hep_assessment.py` 与 `scripts/run_hep_solver_batch.py` 中默认启用 `sandbox="opensandbox"`，自动回传 `solution/` 与 `deepseek_harness_events.jsonl`，与 `hep_evaluator.py`、`hep_trace_metrics.py`、`hep_judge.py` 无缝衔接。

### 3. 单篇小规模试实验验收（通过后再扩展批量任务）

- [X] **执行单篇端到端试实验**：已在含官方 `.root` 数据的 AMS-02 氦同位素论文（`PhysRevLett.123.181102`，`tables-smi-smxxi.root`）上跑通 `Builder (root-mcp + PyROOT 出题) -> Reviewer (root-mcp 独立审校) -> OpenSandbox Solver (Docker 断网沙箱内 root-mcp 解题) -> Evaluator -> Judge` 全链路（产物见 `runs/20261213-root-opensandbox-pilot/`）。
- [X] **核查试实验关键中间态与隔离边界**：
  - 全量单元测试 `pytest` **102 passed**；6 项沙箱实机隔离探针全部通过（`hidden_dir_visible=false`、`real_key_leaked_in_env=false`、`task_readonly_enforced=true`、`external_web_blocked=true`、`vault_llm_http_status=200`、原生 `PyROOT` 读取 `3871` 点无误）；
  - 出题代理真实调用 `mcp__root__inspect_file`、`mcp__root__run_root_code`、`mcp__root__run_rdataframe` 生成原生 CERN ROOT `TTree` 题包 `he-ratio-rigidity-powerlaw`（`data/he_flux_periods.root`，`546` 行 × `13` 分支，参考谱指数 `-0.2913`），`validate_package` 零错误零警告通过，独立 `Reviewer` 以 `accepted` 通过；
  - `OpenSandbox` 强隔离 `Solver`（`Sage-A1.5`）在沙箱内调用 `mcp__root__inspect_file`、`mcp__root__list_branches`、`mcp__root__read_branches` 完整产出 JSON、图像与分析报告，确定性数值评分获得满分 **`1.0000`（`passed=true`）**，`Judge` 产出完整原子化评分（`rubric_score=0.64`）与轨迹门控核查报告，退出后实测零残留容器（`Lingering sandbox containers: []`）。
