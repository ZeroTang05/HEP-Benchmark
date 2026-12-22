# CERN ROOT 工具与 Harbor 容器化执行接入说明

本文档说明高能物理科研评测流水线（HEP Benchmark）中 **CERN ROOT 数据分析工具链** 与 **Harbor 容器化沙箱评测后端** 的架构设计、代码接入路径、安全隔离边界及日常运维命令。

## 1. 概述与整体架构

两项核心接入能力共同支撑从原始高能物理论文数据到独立隔离评测的完整链路：

- **CERN ROOT 工具链接入**：基于开源 `root-mcp==0.3.2`（基于 MCP，即 Model Context Protocol 模型上下文协议的服务端）、官方 `CERN ROOT 6.30/02`（`PyROOT` 绑定）与 `uproot==5.7.7`（纯 Python ROOT 文件读取库），贯穿任务生成（Builder）、独立审校（Reviewer）、独立解题（Solver）和科学评审（Judge）四个环节。
- **Harbor 容器化执行接入**：基于 `harbor==0.30.0`（标准化容器沙箱与评测调度框架），将审校通过的 RCB（ResearchClawBench）高能物理题包确定性导出为标准 Harbor 题包，在隔离容器中调度自定义代理 `DeepSeekHarnessHarborAgent` 与独立断网校验器（Verifier），并将交付物、原始事件流和 ATIF（Agent Trajectory Interchange Format，代理轨迹交换格式）轨迹自动回流至本地评测目录。

```mermaid
flowchart TB
    subgraph Host["宿主机编排与流水线层"]
        direction TB
        B["Builder / Reviewer / Judge<br/>DeepSeekHarnessAgent (local)"]
        E["Harbor 题包导出器<br/>hep_harbor.py / export_harbor_tasks.py"]
        S["Solver 评测编排<br/>run_hep_solver_batch.py / hep_assessment.py"]
        J["下游科学评审与汇总<br/>run_hep_judge_batch.py"]
    end

    subgraph Image["统一基础镜像 hep-root-sandbox:latest"]
        direction LR
        I1["CERN ROOT 6.30/02 + PyROOT"]
        I2["root-mcp==0.3.2 + uproot==5.7.7"]
        I3["Node.js 24 + dsh 0.3.0-rc.4"]
    end

    subgraph RootHost["宿主机侧 ROOT MCP 双模式路由"]
        R1["有原生 root-config + root-mcp<br/>直接子进程 stdio 启动"]
        R2["无原生 ROOT (如 macOS)<br/>docker run --network none 启动容器 stdio"]
    end

    subgraph HarborBox["Harbor 隔离评测周期 (Docker / Daytona / Modal)"]
        direction TB
        H1["阶段 1：容器启动 (no-network)<br/>只读挂载 /workspace/task 与 output_contract.json"]
        H2["阶段 2：Agent 解题 (allowlist 出口白名单)<br/>DeepSeekHarnessHarborAgent -> run_task.mjs -> 容器内直连 root-mcp"]
        H3["阶段 3：Verifier 评分 (no-network)<br/>代理退出后注入 /tests/ -> 哈希防篡改校验 -> hep_evaluator.py"]
        H1 --> H2 --> H3
    end

    B -->|"enable_root_mcp=true"| R1
    B -->|"enable_root_mcp=true"| R2
    Image -.->|"stdio 容器底座"| R2
    Image -.->|"FROM 基底镜像"| H1
    S --> E
    E -->|"task.toml + environment/ + tests/"| H1
    H3 -->|"回流 solution/、events.jsonl、trajectory.json、evaluation.json"| S
    S --> J
```

### 核心组件与版本锁定

| 组件 | 锁定版本 / 镜像 | 作用说明 | 声明位置 |
| --- | --- | --- | --- |
| Python 运行时 | `3.12`（`>=3.12,<3.13`） | 宿主机流水线与 Harbor SDK 运行环境 | [.python-version](../.python-version)、[pyproject.toml](../pyproject.toml) |
| Harbor 评测框架 | `harbor==0.30.0` | 标准题包校验、容器生命周期管理、出口白名单与并发调度 | [pyproject.toml](../pyproject.toml) |
| CERN ROOT MCP 服务端 | `root-mcp==0.3.2` | 通过 MCP 向模型暴露 ROOT 文件探查与 PyROOT 执行工具 | [pyproject.toml](../pyproject.toml)、[Dockerfile](../runtime/root-sandbox/Dockerfile) |
| CERN ROOT / PyROOT | `6.30/02` | 原生高能物理数据分析库，支撑 `TTree` / `TH1` / `TGraph` / `RDataFrame` | [Dockerfile](../runtime/root-sandbox/Dockerfile) |
| `uproot` | `uproot==5.7.7` | 宿主机数据契约校验与无 C++ 依赖的 `.root` 快速读取 | [pyproject.toml](../pyproject.toml) |
| DeepSeek Harness | `@deepseek-ai/dsh@0.3.0-rc.4` | 代理执行循环、事件流落盘与 `@deepseek-ai/dsh-mcp-client` MCP 客户端 | [package.json](../runtime/deepseek-harness/package.json) |
| Node.js 运行时 | 容器 `v24.24.0`；宿主机 `^24.22.3 \|\| >=26.13.1` | 运行 `run_task.mjs` 与 `dsh` 无头（headless）代理 | [Dockerfile](../runtime/root-sandbox/Dockerfile)、[package.json](../runtime/deepseek-harness/package.json) |

---

## 2. 统一基础镜像：`hep-root-sandbox:latest`

仓库使用单一镜像定义 [runtime/root-sandbox/Dockerfile](../runtime/root-sandbox/Dockerfile) 同时服务两个场景：宿主机无原生 PyROOT 时的无网络 `root-mcp` 工具容器，以及 Harbor 解题沙箱容器的基底镜像（Base Image）。

### 镜像四层构建结构

1. **多架构 CERN ROOT 基础层**：由 [scripts/build_root_sandbox.sh](../scripts/build_root_sandbox.sh) 自动检测宿主机架构——`arm64`/`aarch64` 默认选用 `rootproject/root:6.30.02-conda`，`x86_64`/`amd64` 默认选用 `rootproject/root:6.30.02-ubuntu22.04`（可通过 `HEP_ROOT_BASE_IMAGE` 覆盖）。
2. **Node.js 24 运行时层**：直接用容器内 Python 标准库按架构拉取 `Node.js v24.24.0` 二进制压缩包并解压至 `/usr/local`，满足 `dsh` 对 Node 版本的硬性要求。
3. **Python 科学计算与 ROOT 工具层**：在与 PyROOT 相同的 Python 环境中安装 `root-mcp==0.3.2`、`uproot==5.7.7`、`awkward`、`numpy`、`scipy`、`pandas`、`matplotlib`、`pillow`、`pymupdf`，并在构建期执行 `import ROOT, uproot, awkward, scipy, pandas, matplotlib, root_mcp, pymupdf` 与 `root-mcp --help` 验证可用性。
4. **预装 DeepSeek Harness 运行时层**：将锁定的 `package.json` 与 `package-lock.json` 复制到 `/opt/hep-runtime/deepseek-harness/`，以 `CI=true npm ci --omit=dev --ignore-scripts` 完成离线锁定安装，运行 `ensure-spawn-helper.mjs` 修正子进程辅助程序权限，并内置 `run_task.mjs`、`research_services.mjs`、`build_task_series.mjs`。Harbor 容器启动后直接复用该层，全程零在线安装。

### 构建命令与代理映射

```bash
bash scripts/build_root_sandbox.sh
```

[scripts/build_root_sandbox.sh](../scripts/build_root_sandbox.sh) 会自动读取宿主机代理配置；当代理指向 `127.0.0.1` 或 `localhost` 时，脚本自动将其重写为 `host.docker.internal` 传入 Docker 构建参数，确保构建容器能够正常访问上游镜像源。

---

## 3. 第一部分：CERN ROOT 工具接入实现

### 3.1 MCP 客户端注入与双模式启动路由

所有代理执行统一经过桥接脚本 [runtime/deepseek-harness/run_task.mjs](../runtime/deepseek-harness/run_task.mjs)。当请求 JSON 中 `enable_root_mcp === true` 时，`run_task.mjs` 自动完成两件事：

1. **动态注入 MCP 客户端插件**：通过 `requireFromHere.resolve("@deepseek-ai/dsh-mcp-client")` 解析内置 MCP 客户端路径，向 `deepseek_harness_model.patch.yml` 追加 `hep-root-mcp` 插件条目（`transport: "stdio"`、`serverName: "root"`、`toolCallTimeoutMs: 180000`、`failOnStartupError: true`），向大模型暴露 `mcp__root__*` 系列工具（包括 `inspect_file`、`list_branches`、`read_branches`、`run_root_code`、`run_rdataframe`、`run_root_macro` 等）。
2. **双模式自动路由 `resolveRootMcpSpawn(workspace)`**：根据当前执行环境自动选择启动方式，保持宿主机和容器内行为完全一致。

```mermaid
flowchart LR
    A["enable_root_mcp === true"] --> B{"检测 PATH 中同时存在<br/>root-config 与 root-mcp？"}
    B -->|"是（容器内 / 已装原生 ROOT 环境）"| C["直接启动本地子进程<br/>root-mcp --data-path workspace ..."]
    B -->|"否（macOS 等无原生 PyROOT 宿主机）"| D{"docker image inspect<br/>hep-root-sandbox:latest 存在？"}
    D -->|"否"| E["立即抛出错误终止 (fast-fail)"]
    D -->|"是"| F["启动无网络 stdio 容器<br/>docker run --rm -i --network none<br/>-v workspace:workspace -w workspace<br/>hep-root-sandbox:latest root-mcp ..."]
```

在宿主机容器模式下，工作区按**完全相同的绝对路径**挂载（`-v <workspace>:<workspace> -w <workspace>`），因此大模型传入的相对路径和绝对路径在容器内均可直接解析；同时使用 `--network none` 彻底阻断工具容器联网。

### `root-mcp` 启动参数与安全边界

| 参数 | 实际取值 | 说明 |
| --- | --- | --- |
| `--data-path` | `<workspace>`（容器内为 `/workspace`） | ROOT 数据文件默认根目录 |
| `--allowed-root` | `<workspace>` 与 `/tmp` | 严格限制 `root-mcp` 可读写的文件系统根目录 |
| `--export-path` | `/tmp/root_mcp_output` | ROOT 导出图像或中间产物的隔离目录 |
| `--root-workdir` | `/tmp/root_mcp_native` | PyROOT 代码与宏（macro）执行临时目录 |
| `--root-timeout` | `150`（秒） | 单次 ROOT 脚本或 `RDataFrame` 执行超时上限（外层 MCP 调用超时 `180000 ms`） |
| `--log-level` | `ERROR` | 避免非错误日志污染 stdio JSON-RPC（远程过程调用）协议通道 |
| `--no-allow-remote` | 固定开启 | 禁止通过 XRootD 或 HTTP 读取远程 ROOT 文件 |
| `--enable-root` | 固定开启 | 启用原生 CERN ROOT / PyROOT 执行能力 |

### 3.2 全流水线四环节接入矩阵

| 环节 | 触发策略 | 代码接入位置 | 具体职责与配套机制 |
| --- | --- | --- | --- |
| **Builder（任务生成）** | 对所有 HEP 目标自动开启（`enable_root_mcp: is_hep_target(target)`） | [initializer.py](../sources/ResearchFactory/researchfactory/taskgen/tasks/researchclawbench/initializer.py) | 配合 [SKILL.md](../sources/ResearchFactory/researchfactory/taskgen/tasks/researchclawbench/SKILL.md)、[hep_protocol.md](../sources/ResearchFactory/researchfactory/taskgen/tasks/researchclawbench/hep_protocol.md)、[hep_task_builder.md](../sources/ResearchFactory/researchfactory/taskgen/tasks/researchclawbench/hep_task_builder.md)、[hep_research_playbook.md](../sources/ResearchFactory/researchfactory/taskgen/tasks/researchclawbench/hep_research_playbook.md) 与 [paper_assets.py](../sources/ResearchFactory/researchfactory/recall/paper_assets.py)：当 `_paper_cache/sources/` 存在官方 `.root` 文件时，使用 `mcp__root__*` 与 PyROOT 探查处理数据，剔除泄露答案的派生分支后以原生 `.root` 形式存入 `task/data/*.root`，并基于该文件计算隐藏参考值 |
| **Reviewer（独立审校）** | 全审、第 1 层初筛（triage）、第 2 层深审全部固定开启（`enable_root_mcp: True`） | [reviewer.py](../sources/ResearchFactory/researchfactory/taskgen/tasks/researchclawbench/reviewer.py)、[hep_review_precheck.py](../sources/ResearchFactory/researchfactory/taskgen/tasks/researchclawbench/hep_review_precheck.py) | 审校代理可直接用 `mcp__root__*` 核验 `task/data/*.root` 分支结构与物理单位；第 0 层确定性快检 `hep_review_precheck.py` 试跑 `target_study/evaluator/*.py` 时，若宿主机抛出 `No module named 'ROOT'` 且检测到 Docker，自动切换至无网络 `hep-root-sandbox:latest` 容器中以 `python3` 执行校验；`check_triage_safety` 保护 `data/*.root` 不被初筛环节误修改 |
| **Solver（独立解题）** | 固定开启（`enable_root_mcp: True`） | [hep_assessment.py](../sources/ResearchFactory/researchfactory/taskgen/tasks/researchclawbench/hep_assessment.py)、[hep_harbor_agent.py](../sources/ResearchFactory/researchfactory/taskgen/agents/hep_harbor_agent.py) | 在 Harbor 容器内走原生直连 `root-mcp`，零二次容器开销；`SOLVER_POLICY` 明确告知代理可调用 `mcp__root__*` 工具与原生 `PyROOT` / `uproot` |
| **Judge（科学评审）** | 按需开启（`enable_root_mcp: has_root_data`） | [hep_judge.py](../sources/ResearchFactory/researchfactory/taskgen/tasks/researchclawbench/hep_judge.py) | 自动扫描 `task/data/` 下是否存在 `.root` 文件；包含 `.root` 数据时自动挂载 `root-mcp`，便于评审代理独立核查 Solver 的 `.root` 读取与分析结果 |

### 3.3 `.root` 数据契约校验与工具调用指标

- **结构与数值契约校验（[hep_contract.py](../sources/ResearchFactory/researchfactory/taskgen/tasks/researchclawbench/hep_contract.py)）**：允许数据后缀为 `.csv`、`.tsv`、`.root`。`_read_root_data()` 基于 `uproot` 原生解析四类 CERN ROOT 数据结构，并与既有表格分箱、不确定度、来源哈希（`source_provenance.json`）校验逻辑打通：
  1. **`TTree` / `RNTuple`**：`quantity_type == "differential"` 时读取一维分支列执行分箱与误差校验；`quantity_type == "event_level"`（事例级树，允许 `independent_variable.binning: "unbinned"`）时核验目标分支存在性及非空事例数（`num_entries > 0`）。
  2. **单个 `TGraph` / `TGraphErrors` / `TGraphAsymmErrors`**：自动提取 `fX`、`fY`、`fEX`/`fEY`、`fEXlow`/`fEXhigh`、`fEYlow`/`fEYhigh` 并推导 `bin_low`、`bin_high`。
  3. **多 `TGraph` 列集合**：兼容 AMS-02 官方 `.root` 测量表格式，按每个 `TGraph` 对象的 `fY` 向量组装等长数据表。
  4. **`TH1` 一维直方图及其同分箱伴随直方图**：自动提取 `bin_low`、`bin_high`、`bin_center`、主直方图数值与方差开方误差（`<hist_name>_err`）。
  - 元数据旁车 `researchfactory.hep_data_metadata.v1` 支持通过可选字段 `"root_object"` 显式指定目标 ROOT 对象名。
- **工具调用轨迹统计（[hep_trace_metrics.py](../sources/ResearchFactory/researchfactory/taskgen/tasks/researchclawbench/hep_trace_metrics.py)）**：读取未截断的原始事件流 `deepseek_harness_events.jsonl`，自动统计包含 `mcp__root__*` 在内的每个工具的调用总次数、成功数、失败数及失败类型（`harness_error` 代理框架错误、`non_zero_exit` 命令非零退出），输出 `tool_call_metrics.json` 并汇入批次报告。

---

## 4. 第二部分：Harbor 容器化执行接入实现

### 4.1 端到端调度链路与模块职责

```mermaid
sequenceDiagram
    participant CLI as 编排脚本<br/>run_hep_solver_batch.py / hep_assessment.py
    participant Adapter as DeepSeekHarnessAgent<br/>deepseek_harness.py
    participant HarborMod as Harbor 调度层<br/>hep_harbor.py
    participant Engine as Harbor Job 引擎<br/>(Docker / Daytona / Modal)
    participant Agent as DeepSeekHarnessHarborAgent<br/>hep_harbor_agent.py
    participant Verifier as 断网 Verifier<br/>hep_harbor_verify.py

    CLI->>Adapter: generate(TaskGenJob, sandbox="harbor", harbor_env="docker")
    Adapter->>HarborMod: run_in_harbor(request, timeout, task_root, env_type)
    HarborMod->>HarborMod: export_harbor_task() 导出标准题包 + TaskConfig.model_validate 校验
    HarborMod->>Engine: Job.create(JobConfig) + job.run()
    Engine->>Engine: 构建/启动任务容器 (no-network) + 挂载 egress-control 出口边车
    Engine->>Agent: install() 运行时健康检查 (零在线安装)
    Engine->>Agent: run(instruction, environment, context) (allowlist 白名单模式)
    Agent->>Agent: 上传无密钥请求 JSON + 通过环境变量注入 API 密钥
    Agent->>Engine: 容器内执行 node run_task.mjs (原生直连 root-mcp)
    Agent->>Agent: 同步 /logs/agent/ -> events_to_atif_trajectory() 写出 trajectory.json
    Engine->>Engine: 代理退出 -> 切换 no-network -> 注入隐藏 /tests/
    Engine->>Verifier: 执行 /tests/test.sh -> python3 /tests/hep_verify.py
    Verifier->>Verifier: 校验 public_manifest.json SHA-256 -> 运行自包含 hep_evaluator.py
    Verifier-->>Engine: 写出 /logs/verifier/evaluation.json 与 reward.json
    Engine->>Engine: 回收 /workspace/solution 与日志 -> delete=True 销毁容器
    HarborMod->>HarborMod: collect_harbor_trial_outputs() 映射回 HEP 目录布局
    HarborMod-->>CLI: 返回 AgentResult + harbor_evaluation.json + trajectory.json
```

### 核心模块职责对照

| 模块路径 | 核心符号 | 职责说明 |
| --- | --- | --- |
| [hep_harbor.py](../sources/ResearchFactory/researchfactory/taskgen/tasks/researchclawbench/hep_harbor.py) | `export_harbor_task`、`export_harbor_dataset`、`resolve_allowed_hosts`、`run_in_harbor`、`run_harbor_batch`、`collect_harbor_trial_outputs` | RCB → 标准 Harbor 题包确定性导出、域名白名单解析、Harbor `Job` 单题/批量并发调度与产物回流 |
| [hep_harbor_agent.py](../sources/ResearchFactory/researchfactory/taskgen/agents/hep_harbor_agent.py) | `DeepSeekHarnessHarborAgent`、`events_to_atif_trajectory`、`resolve_docker_upstream_proxy` | 继承 `BaseInstalledAgent` 的自定义 Harbor 代理，负责容器内运行 `run_task.mjs`、凭据与代理安全控制及 ATIF 轨迹转换 |
| [hep_harbor_verify.py](../sources/ResearchFactory/researchfactory/taskgen/tasks/researchclawbench/hep_harbor_verify.py) | `collect_public_manifest`、`verify_public_manifest`、`run_verifier` | 容器内断网 Verifier：校验公开输入哈希防篡改、复用确定性评分器并生成 `evaluation.json` 与 `reward.json` |
| [deepseek_harness.py](../sources/ResearchFactory/researchfactory/taskgen/agents/deepseek_harness.py) | `DeepSeekHarnessAgent.generate` | 按 `request["sandbox"]` 路由至 `run_in_harbor`（`harbor`）或本地进程（`local`） |
| [hep_assessment.py](../sources/ResearchFactory/researchfactory/taskgen/tasks/researchclawbench/hep_assessment.py) | `run_solver`、`run_assessment` | 默认以 `HEP_SOLVER_SANDBOX=harbor`、`HEP_HARBOR_ENV=docker` 执行 Solver，优先消费 `harbor_evaluation.json` 并串联下游 Judge |
| [export_harbor_tasks.py](../scripts/export_harbor_tasks.py) / [__main__.py](../sources/ResearchFactory/researchfactory/__main__.py) | `scripts/export_harbor_tasks.py`、`researchfactory hep-export-harbor` | 独立批量导出 `reviewed/` 题库为标准 Harbor 题包集与 `dataset.toml` 清单 |
| [run_hep_solver_batch.py](../scripts/run_hep_solver_batch.py) | `solve_and_score_one`、`main` | 并行批量 Solver 评测入口，默认 `--sandbox harbor --env docker`，支持 `daytona`/`modal` 云端环境与断点续跑 |

### 4.2 确定性题包导出器：RCB 到标准 Harbor 格式

`export_harbor_task()` 将单道审校通过的 `reviewed/<task>/task/` 转换为完全自包含的标准 Harbor 目录结构：

```text
<harbor_task_dir>/
├── instruction.md                         # SOLVER_POLICY + 公开数据清单 + 题面
├── task.toml                              # 经 Harbor TaskConfig.model_validate 强校验的配置
├── environment/                           # 代理运行期可见环境层
│   ├── Dockerfile                         # FROM hep-root-sandbox:latest + 公开输入只读锁
│   ├── output_contract.json               # 剥离参考答案与容差的公开提交契约
│   └── task/                              # CONTRACT.export_public 导出的纯公开输入
├── tests/                                 # 隐藏校验层（代理退出后才注入容器 /tests/）
│   ├── test.sh                            # Verifier 入口脚本
│   ├── hep_verify.py                      # hep_harbor_verify.py 副本
│   ├── public_manifest.json               # 公开输入全量文件 SHA-256 清单
│   ├── rf_eval/                           # 自包含 hep_evaluator.py 与 hep_rubric.py 副本
│   └── target_study/
│       ├── evaluator/
│       │   ├── schema.json                # 隐藏评分规则与容差
│       │   └── reference.json             # 隐藏参考答案数值
│       ├── checklist.json                 # （可选）评分清单
│       └── package_contract.json          # （可选）题包合同元数据
└── solution/                              # （可选）Oracle 正对照目录
    ├── solve.sh                           # 复制参考答案至 /workspace/solution/
    └── assets/
```

各层导出关键实现：

- **公开层与只读锁定（`environment/`）**：调用 `CONTRACT.export_public()` 严格排除 `target_study/`，生成公开 `output_contract.json`；动态生成的 `Dockerfile` 继承 `hep-root-sandbox:latest`，在构建期执行：
  ```dockerfile
  RUN mkdir -p /workspace/solution && chmod -R a-w /workspace/task /workspace/output_contract.json
  ```
- **自包含测试层（`tests/`）**：`_stage_verifier_modules()` 将 `hep_evaluator.py`、`hep_rubric.py` 复制到 `tests/rf_eval/` 并补齐 `__init__.py`，再将 `hep_harbor_verify.py` 复制为 `tests/hep_verify.py`，使导出的 Harbor 题包脱离本仓库目录依然可独立运行与评分。
- **`task.toml` 强校验**：构造 `schema_version = "1.4"` 的配置字典后，先交由 Harbor 的 Pydantic 模型 `HarborTaskConfig.model_validate()` 校验，再调用 `validated.model_dump_toml()` 落盘。核心配置项如下：
  - `artifacts`：声明 `[{source = "/workspace/solution", destination = "solution"}]`，由 Harbor 在 Trial 结束时自动提取交付物。
  - `task.name`：由 `sanitize_harbor_task_name()` 规整为合法 `hep/<slug>` 格式（长度上限 96 字符）。
  - `[environment]`：`os = "linux"`、`cpus`（默认 `4`）、`memory_mb`（默认 `8192`）、`gpus = 0`、`network_mode = "no-network"`，并可选写入 `[[environment.mcp_servers]]` 声明 `root-mcp` stdio 服务元数据。
  - `[agent]`：`timeout_sec`（默认 `1800.0`）、`network_mode = "allowlist"` 及 `allowed_hosts`（由 `resolve_allowed_hosts()` 提取当前推理端点域名与显式配置的上游代理主机）。
  - `[verifier]`：`timeout_sec = 300.0`、`network_mode = "no-network"`。

批量导出 `export_harbor_dataset()` 还会自动筛选 `status == "ok"` 且 `validation_ok is True` 的审校任务，同时生成 Harbor 标准的 `dataset.toml`（`schema_version = "1.0"`）与 `export_manifest.json`。

### 4.3 自定义 Harbor 代理：`DeepSeekHarnessHarborAgent`

[hep_harbor_agent.py](../sources/ResearchFactory/researchfactory/taskgen/agents/hep_harbor_agent.py) 实现了继承自 `harbor.agents.installed.base.BaseInstalledAgent` 的专用代理类 `DeepSeekHarnessHarborAgent`，通过 `import_path = "researchfactory.taskgen.agents.hep_harbor_agent:DeepSeekHarnessHarborAgent"` 与 `skip_model_parsing = True` 接入 Harbor `JobConfig`。

- **能力声明**：声明 `AgentCapabilities(base_url=True, atif=True, reasoning_effort=True, mcp_servers=True)`，模型端点与密钥变量名通过 `AgentConfig.kwargs`（`dsh_base_url`、`api_key_env`、`provider`、`api`、`context_window` 等）显式传递。
- **零在线安装 `install()`**：仅校验容器内预装的 `/opt/hep-runtime/deepseek-harness/run_task.mjs`、`node --version`、`root-mcp --help` 与 `python3 -c 'import ROOT'` 就绪。
- **凭据隔离与出口代理收紧**：
  - `build_container_request()` 生成容器内请求文件 `/logs/agent/deepseek_harness_request.json`（固定 `workspace = "/workspace"`、`trace_dir = "/logs/agent"`、`harness_home = "/tmp/dsh-home"`、`enable_root_mcp = True`），文件中仅写密钥环境变量名 `api_key_env`，严禁写入真实 API 密钥。
  - `build_exec_env()` 在调用 `exec_as_agent()` 时将真实 API 密钥仅作为容器进程环境变量注入。
  - `resolve_docker_upstream_proxy()` 仅在显式设置 `HEP_SANDBOX_UPSTREAM_PROXY`（且值不为 `none`/`off`/`false`/`0`）时启用容器代理并将 `127.0.0.1`/`localhost` 转换为 `host.docker.internal`；默认将容器内 `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` 全部置空且 `NODE_USE_ENV_PROXY=0`，保证容器外联流量强制经过 Harbor 内置的透明 `nftables + gost` 出口控制边车（egress-control sidecar）域名白名单检查。
- **日志回收与 ATIF 轨迹转换**：`run()` 的 `finally` 块在代理正常或异常退出后均将 `/logs/agent/` 同步回宿主机，调用 `_populate_context_from_logs()` 与 `events_to_atif_trajectory()`：
  - 将 `deepseek_harness_events.jsonl` 中的 `session`、`thinking`、`text`、`tool_call`、`tool_result`、`status`、`final` 与 `usage` 逐步骤转换为符合 Harbor Pydantic 校验的 ATIF `trajectory.json`。
  - 同步计算 `tool_call_metrics`，并将 `n_input_tokens`、`n_output_tokens`、`n_cache_tokens` 及元数据回填至 Harbor `AgentContext`。

### 4.4 独立断网 Verifier 与防篡改机制

代理退出后，Harbor 自动将容器网络切换为 `no-network`，将隐藏目录 `tests/` 挂载至 `/tests/` 并执行 `/tests/test.sh`，调用 [hep_harbor_verify.py](../sources/ResearchFactory/researchfactory/taskgen/tasks/researchclawbench/hep_harbor_verify.py)：

1. **公开输入完整性校验**：`verify_public_manifest()` 重新计算容器内 `/workspace/task/` 与 `/workspace/output_contract.json` 的全量文件 SHA-256 哈希，并与导出期锁定的 `/tests/public_manifest.json` 逐项比对。一旦检测到任意文件缺失、内容被篡改或夹带多余文件，立即判定失败（`passed = False`、`score = 0.0`、`tampered_public_inputs = True`、`public_inputs_intact = 0`）。
2. **确定性评分与指标输出**：完整性通过后，将 `/tests/rf_eval` 加入 `sys.path`，调用自包含的 `HepEvaluatorContract.evaluate()` 对 `/workspace/solution` 打分，并同时产出两个文件：
   - `/logs/verifier/evaluation.json`：完整 HEP 确定性评分明细（与宿主机 `researchfactory hep-score` 逐字段一致）。
   - `/logs/verifier/reward.json`：严格有限数值（finite float/int）的 Harbor 标准指标对象，包含 5 个字段：`reward`、`deterministic_score`、`deterministic_passed`（`0` 或 `1`）、`numeric_pass_rate`、`public_inputs_intact`（`0` 或 `1`）。

### 4.5 产物回流与批量并发调度

`collect_harbor_trial_outputs()` 将 Harbor Trial 产物映射回既有 HEP 目录结构，使上游断点续跑（缓存指纹 `hep_solver.v4`）与下游 `scripts/run_hep_judge_batch.py` 零改动直接消费：

| Harbor Trial 原始路径 | 回流后 HEP 本地路径 | 下游用途 |
| --- | --- | --- |
| `<trial_dir>/artifacts/solution/` | `<attempt_ws>/solution/` | Solver 最终提交代码、数值 JSON、图表与报告 |
| `<trial_dir>/agent/deepseek_harness_events.jsonl` | `<trace_dir>/deepseek_harness_events.jsonl` | `hep_trace_metrics.py` 工具指标统计与 Judge 过程证据 |
| `<trial_dir>/agent/trajectory.json` | `<trace_dir>/trajectory.json` | Harbor 标准 ATIF 轨迹归档 |
| `<trial_dir>/verifier/evaluation.json` | `<trace_dir>/harbor_evaluation.json` → `scores/<task>/evaluation.json` | `hep_assessment.py` 与 `run_hep_solver_batch.py` 优先读取，直接供 Judge 使用 |
| `<trial_dir>/result.json` 与 `<trial_dir>/verifier/*` | `<trace_dir>/harbor_trial/` | 保留 Harbor 原始 Trial 结果、`reward.json` 与 `test-stdout.txt` 便于审计 |
| `<trial_dir>/agent/deepseek_harness_result.json` | `<attempt_ws>/deepseek_harness_result.json` | 补写 `sandbox_backend: "harbor"`、`trajectory_path`、`harbor_evaluation_path`、`harbor_reward` |

系统同时提供两种并发调度模式：
- **单题封装 + 线程池并发（`run_in_harbor` + `scripts/run_hep_solver_batch.py`）**：每题独立触发一次 Harbor `Job`（`n_concurrent_trials=1`、`delete=True`），外层由 `ThreadPoolExecutor` 按 `--workers` 并发调度，支持单题异常隔离、实时写入 `solver_batch_report.json` 与按 `solver_status.json` 断点续跑。
- **Harbor 原生批量调度（`run_harbor_batch`）**：在单个 `JobConfig` 中传入全部导出题包并设置 `n_concurrent_trials=workers`，由 Harbor 原生并发引擎统一调度。

---

## 5. 安全隔离边界汇总

| 安全维度 | 具体落地机制 | 验证位置 |
| --- | --- | --- |
| **隐藏答案零可见** | `environment/` 仅含 `CONTRACT.export_public` 输出；`tests/`（含 `schema.json`、`reference.json`、`checklist.json`）在代理退出后才挂载至 `/tests/` | `export_harbor_task()` |
| **公开输入双保险防篡改** | 镜像构建期对 `/workspace/task` 与 `/workspace/output_contract.json` 执行 `chmod -R a-w`；Verifier 启动时再次执行全量 SHA-256 哈希核验 | `Dockerfile`、`hep_harbor_verify.py` |
| **分阶段网络出口管控** | `environment` 与 `verifier` 阶段为 `no-network`；`agent` 阶段为 `allowlist` 白名单，经 Harbor `nftables + gost` 透明边车拦截非白名单域名；默认关闭容器代理避免经宿主机代理绕过 | `hep_harbor.py`、`hep_harbor_agent.py` |
| **推理凭据零落盘** | `deepseek_harness_request.json` 仅记录 `api_key_env` 变量名；真实 API 密钥仅通过进程环境变量传入，不写入任何容器文件或日志产物 | `build_container_request()`、`build_exec_env()` |
| **`root-mcp` 路径与远端隔离** | 固定 `--allowed-root` 仅含工作区与 `/tmp`、`--no-allow-remote` 禁连远端；宿主机容器模式附加 `--network none` | `run_task.mjs`、`hep_harbor.py` |
| **资源限额与容器自动销毁** | `task.toml` 强制限制 CPU（默认 4 核）、内存（默认 8192 MB）与超时；`EnvironmentConfig(delete=True)` 确保每次 Trial 结束后自动销毁容器 | `hep_harbor.py` |

---

## 6. 常用命令与环境变量速查

### 6.1 常用运维命令

**1. 构建或更新统一镜像**

```bash
bash scripts/build_root_sandbox.sh
```

**2. 批量导出审校题库为标准 Harbor 题包集**

```bash
# 方式 A：使用导出脚本（支持从 model_profiles.json 自动解析模型域名加入 allowlist）
.venv/bin/python scripts/export_harbor_tasks.py \
  --review-root runs/<run_id>/reviewed \
  --output-root runs/<run_id>/harbor_dataset \
  --profile minimax

# 方式 B：使用 researchfactory 子命令
.venv/bin/researchfactory hep-export-harbor \
  --review-root runs/<run_id>/reviewed \
  --output-root runs/<run_id>/harbor_dataset \
  --allowed-host api.minimaxi.com
```

**3. 使用 Harbor CLI 执行 Oracle（正对照）与 Nop（零对照）检验**

```bash
# Oracle 正对照（需导出时携带 solution/）：预期 reward=1.0
.venv/bin/harbor run --path <harbor_task_dir> --agent oracle --env docker

# Nop 零对照：预期 reward=0.0
.venv/bin/harbor run --path <harbor_task_dir> --agent nop --env docker
```

**4. 在 Harbor 容器沙箱中批量运行 Solver 评测**

```bash
# 本地 Docker 沙箱（默认 --sandbox harbor --env docker）
.venv/bin/python scripts/run_hep_solver_batch.py \
  --review-root runs/<run_id>/reviewed \
  --output-root runs/<run_id>/eval_minimax \
  --profile minimax \
  --sandbox harbor \
  --env docker \
  --workers 3 \
  --solver-timeout 1500 \
  --no-proxy

# 切换云端沙箱后端（daytona 或 modal）
.venv/bin/python scripts/run_hep_solver_batch.py \
  --review-root runs/<run_id>/reviewed \
  --output-root runs/<run_id>/eval_cloud \
  --profile minimax \
  --sandbox harbor \
  --env daytona \
  --workers 8
```

### 6.2 核心环境变量

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `HEP_ROOT_SANDBOX_IMAGE` | `hep-root-sandbox:latest` | 宿主机 `root-mcp` 容器、审校快检及 Harbor 任务容器共用基础镜像 |
| `HEP_ROOT_BASE_IMAGE` | 按架构自动选择（ARM64 为 `6.30.02-conda`，AMD64 为 `6.30.02-ubuntu22.04`） | 构建 `hep-root-sandbox:latest` 时覆盖底层 CERN ROOT 官方镜像 |
| `HEP_SOLVER_SANDBOX` | `harbor` | Solver 默认运行模式，可选 `harbor` 或 `local`（本地调试） |
| `HEP_HARBOR_ENV` | `docker` | Harbor 执行后端，可选 `docker`、`daytona`、`modal` |
| `HEP_SOLVER_SANDBOX_CPU` | `4` | 单个 Harbor 容器 CPU 核数配额 |
| `HEP_SOLVER_SANDBOX_MEMORY_MB` | `8192` | 单个 Harbor 容器内存上限（MB） |
| `HEP_SANDBOX_UPSTREAM_PROXY` | 未设置（关闭） | 仅在需要容器经显式上游代理访问推理接口时设置；设为 `none`/`off`/`false`/`0` 或留空则直连并由 Harbor `allowlist` 管控 |
| `DEEPSEEK_HARNESS_NODE` | `node` | 指定宿主机运行 `run_task.mjs` 的 Node.js 二进制路径（可在 `.env.runtime` 中配置） |

---

## 7. 测试与验证入口

两项接入的自动化契约测试位于：

- [test_hep_harbor.py](../sources/ResearchFactory/tests/test_hep_harbor.py)：覆盖标准 Harbor 题包导出与 `TaskConfig` 校验、Oracle/Nop 及公开文件篡改拦截的 Verifier 校验、Harbor 与宿主机 `hep-score` 一致性、`DeepSeekHarnessHarborAgent` 凭据零落盘与代理收紧策略、ATIF `trajectory.json` 转换校验、以及 `collect_harbor_trial_outputs()` 产物回流。
- [test_taskgen_deepseek_harness.py](../sources/ResearchFactory/tests/test_taskgen_deepseek_harness.py)：覆盖 `enable_root_mcp`、`sandbox="harbor"`、`harbor_env` 请求契约与 `dsh` 运行时桥接检查。

运行全量单元测试回归：

```bash
.venv/bin/python -m pytest
```
