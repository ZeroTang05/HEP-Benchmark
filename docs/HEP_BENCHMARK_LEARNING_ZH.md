# HEP 科研智能体评测设计与容器化学习文档

HEP 可以直接借鉴三项做法。用 **ScienceAgentBench 和 SciCode** 改进题面与可执行交付，用 **PaperBench 和 CORE-Bench v1.1** 校准评分，再把 **解题代码的独立重跑** 放进新容器。首轮选三道 AMS-02 真题验证，优先解决已经出现的两个问题：题面替解题者做了科研判断，以及核心结论写反仍得到高分。

## HEP 现有基础与改进点

HEP 已从 31 篇 AMS-02 论文生成并审核 94 道题，覆盖八项科研能力。11 月 30 日的实评报告记录了 89 道有科学评审结果的题，其中 70 道被评审标为通过、19 道待复核，另有 5 道未评估。这里记录的是本轮评审状态，后续可以沿用这批真实答卷做评分校准。 [题库总览](../README.md) · [11 月 30 日实评报告](../runs/20261130-192321-ams02-sage-a15-assessment/batch_report.json)

| 环节 | 现有机制                                                                                                               | 适合补上的能力                                                                           |
| ---- | ---------------------------------------------------------------------------------------------------------------------- | ---------------------------------------------------------------------------------------- |
| 出题 | 每题有独立公开输入、输出约定、隐藏参考值和两级评分清单。                                                               | 逐项核对题面承诺、评分条目和可观察证据；让解题者从资料中自行决定分析步骤。               |
| 解题 | Solver（解题代理）获得公开任务目录和 `output_contract.json`，提交 `solution/`。评分前检查公开资料的文件指纹。      | 计算题明确声明可执行入口。固定提交后，用原始输入在干净环境重新生成结果。                 |
| 评分 | 程序检查文件和数值。Judge（科学评审）逐项判定并给理由，程序按权重汇总。批次报告已记录 `fully_accepted`（完全通过）。 | 补齐数值自洽检查，为现有通过字段加上独立重跑和核心项规则，使用专家复核过的答卷校准评审。 |

[题包规范](../sources/ResearchFactory/researchfactory/taskgen/tasks/researchclawbench/hep_protocol.md) · [解题与评测入口](../sources/ResearchFactory/researchfactory/taskgen/tasks/researchclawbench/hep_assessment.py) · [科学评审实现](../sources/ResearchFactory/researchfactory/taskgen/tasks/researchclawbench/hep_judge.py) · [项目改进记录](../todo.md)

## 各基准最值得借鉴的做法

| 基准                                                | 任务和评分怎么设计                                                                                                                                             | HEP 可以怎么用                                                                                                                                                                                                                                                                            |
| --------------------------------------------------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **ScienceAgentBench**                         | 从真实论文抽取独立任务，专家多轮核验。统一提交可独立运行的 Python 程序，同时检查执行、结果和成本。                                                             | 计算题在当前 `results.json`、图表或报告之外，要求一个可重复执行的入口。给定真实数据、科学目标和输出约定，让代理自行决定数据处理与求解策略。 [论文](https://arxiv.org/abs/2410.05080) · [官方实现](https://github.com/OSU-NLP-Group/ScienceAgentBench)                                    |
| **SciCode**                                   | 把科学编程主问题拆成有依赖的子问题，用专家编写的数值测试逐步验收。提供带背景和不带背景两种设置。                                                               | 对拟合题在评测端分别记录观测量构造、统计量、拟合与最终结论的检查。选少量题设计同题双版本，两版保持科学口径一致，用额外方法背景衡量知识支持带来的变化。 [论文](https://arxiv.org/abs/2407.13168) · [评测实现](https://github.com/scicode-bench/SciCode/tree/main/eval)                      |
| **DiscoveryBench**                            | 在各子假设上分别检查适用情境、变量和关系，避免只按最终文本匹配。                                                                                               | 把开放式物理假设写成“在哪些能区或时段、哪些观测量、预期什么关系、什么证据会削弱假设”。允许多种解释，用可检验性、证据和物理约束评估。 [论文第 4.3 节](https://arxiv.org/html/2407.01725#S4.SS3)                                                                                           |
| **PaperBench**                                | 将评分拆为代码实现、实际执行、结果匹配三类。用 JudgeEval（评审器测评）将模型判定与人工逐项判定比较。                                                           | 让“实现方法”“从原始输入执行”“重跑产物支持结论”各有证据。先用真实答卷校准 Judge，在已有两级评分清单内完成。 [评分设计](https://arxiv.org/html/2504.01848v1) · [JudgeEval](https://github.com/openai/preparedness/tree/main/project/paperbench/paperbench/judge/judge_eval)            |
| **CORE-Bench / SUPER**                        | 复现已有科研项目。CORE-Bench v1.1 用运行记录查找错误与得分捷径，并继续测效率、重复运行的稳定性和分布外泛化。SUPER 将科研仓库的环境配置与执行拆为可诊断的任务。 | 固定题目、运行框架和预算比较模型。用独立的失败状态标出数据、依赖、执行与科学结论的问题。留出整篇论文或整个任务族做跨题泛化检验，避免同源题跨集合。 [CORE-Bench v1.1](https://arxiv.org/abs/2606.26158) · [SUPER](https://arxiv.org/abs/2409.07440)                                         |
| **BixBench**                                  | 以真实分析目录提供数据，在容器内运行 Jupyter（交互式笔记本），保留最终答案、笔记本和工具轨迹。                                                                 | 允许长程分析使用笔记本。提交时清空运行状态，从干净内核按顺序重跑，并导出统一的结果文件。用输出和操作记录定位错误。 [论文](https://arxiv.org/abs/2503.00096) · [官方实现](https://github.com/Future-House/BixBench)                                                                         |
| **FrontierScience / LAB-Bench**               | FrontierScience 的研究题使用细粒度评分标准。LAB-Bench 用短题测读图、读表和文献等独立技能。                                                                     | 给物理推导题单独评关键假设、推导和结论。用读图、读表和实验口径短题诊断能力薄弱点，单独统计端到端科研题成绩。 [FrontierScience](https://arxiv.org/abs/2601.21165) · [LAB-Bench](https://arxiv.org/abs/2407.10362)                                                                           |
| **Autonomous Science Bench / EurekaBench**    | 前者按预算分轮取证，同时检查找到好候选和预测未见结果；后者关注定律约束、未见数据上的预测和科学洞见。                                                           | 可单独做 AMS-02 主动分析题。用已有数据的某些时段或刚度区间作留出集，代理先用给定预算选择分析哪些区段，再提交未开放区段上的预测和可检验解释。 [Autonomous Science Bench](https://asb.open-ssi.org/) · [EurekaBench](https://arxiv.org/abs/2610.00492)                                       |
| **MechHypoBench / ScienceWorld / HyBioBench** | MechHypoBench 强调从观测形成机理假设；ScienceWorld 提供交互状态和行动反馈；HyBioBench 公布了按题打包的 Harbor（智能体评测框架）方案。                          | 跨题复用假设评分模板和动作记录格式。单独诊断“提出解释”和“用证据检验解释”。HyBioBench 的本地公开版本可参考封装约定。 [MechHypoBench](https://arxiv.org/abs/2610.05197) · [ScienceWorld](https://arxiv.org/abs/2203.07540) · [HyBioBench](https://github.com/Tencent-Hunyuan/HyBioBench) |

## 各基准的任务与评分原件

每个基准选一题。题面与评分摘译为中文，保留题号、字段名、交付文件和关键判定值，便于回到原件核对。

### ScienceAgentBench · 卡塔利娜岛坡度与坡向

- **任务。** CSV 中 `instance_id=32` 的 `task_inst` 要求从地形栅格计算坡度与坡向，更新珊瑚和海绵的观测记录，按物种画平均坡度和平均坡向，最终交付 `pred_results/CoralandSponge.png`。 [题面 CSV，查 ID 32](../reference/ScienceAgentBench/dataset/ScienceAgentBench.csv)
- **评分。** 数据行通过 `eval_script_name` 指向 `coral_sponge_eval.py`，脚本随完整评测附件发布。同一道题的专家评分表公开在论文附录 H.4，共 90 分。例如，坐标转栅格索引 15 分，逐点提取坡度与坡向 10 分，两张均值柱状图各 5 分。 [评测附件说明](../reference/ScienceAgentBench/README.md) · [论文附录 H.4](https://arxiv.org/html/2410.05080#A8)

### SciCode · 周期体系的 Ewald 求和

- **任务。** 开发集第 1 行 `problem_id=10` 的 `problem_description_main` 要求输入晶格向量、粒子电荷和坐标，编写 Python 函数计算周期体系的能量。结构化 `sub_steps` 把主问题拆成 11 步，其中 `10.3` 要求返回粒子距离矩阵和粒子对索引。 [任务 JSONL](../reference/SciCode/dataset/problems_dev.jsonl)
- **评分。** `10.3` 的 `test_cases` 用 `np.allclose` 分别比较这两个返回值，两项都通过才通过该断言。脚本按子题编号从 `test_data.h5` 读取参考数组，并运行提交代码与测试。 [同一条数据的子题断言](../reference/SciCode/dataset/problems_dev.jsonl) · [测试执行器](../reference/SciCode/eval/scripts/test_generated_code.py)

### DiscoveryBench · 移民便利化与本地就业

- **任务。** 训练集 `metadata_1.json` 中 `qid=1`、`question_type=relationship`。问题问的是移民变得更容易会如何影响本地劳动力的就业份额。元数据同时列出所需的两份 Stata 数据及列说明。 [任务元数据](../reference/DiscoveryBench/discoverybench/real/train/immigration_offshoring_effect_on_employment/metadata_1.json)
- **评分。** 同一记录的 `true_hypothesis` 给出参考结论：就业份额没有显著变化。评分器先匹配适用情境，再比较变量和关系。对这题可以区分「说错就业指标」与「指标选对，但把不显著写成显著增长」。 [评分实现](../reference/DiscoveryBench/eval/new_eval.py) · [论文第 4.3 节](https://arxiv.org/html/2407.01725#S4.SS3)

### PaperBench · 复现物理约束神经网络的训练研究

- **任务。** `pinn` 样例要求复现论文《Challenges in Training PINNs: A Loss Landscape Perspective》（《训练物理约束神经网络的挑战：损失曲面视角》），提交可运行的 `reproduce.sh`。随题 `addendum.md`（补充说明）划定复现范围，例如第 6.2 节和图 6 不计入本题。 [题目补充说明](../reference/PaperBench/project/paperbench/data/papers/pinn/addendum.md) · [提交要求](../reference/PaperBench/project/paperbench/paperbench/solvers/basicagent/prompts/templates.py)
- **评分。** 同一份 `rubric.json`（评分表）把「实现最终相对 L2 误差的计算」列为代码开发项，权重 1。按指定设置实际训练并测得最终损失和相对 L2 误差，是权重 3 的执行项。图 2 的结果分析另有一条权重 1 的规则，检查是否复现「损失接近 0 时，相对误差仍可能接近 1」的现象。上述数值是对应条目的权重。 [该题评分表](../reference/PaperBench/project/paperbench/data/papers/pinn/rubric.json)

### CORE-Bench v1.1 · 短期温度预报

- **任务。** `capsule-3449234` 的 `task_prompt` 要求用 Python 3 内核运行 `visualize_results.ipynb` 并转成 HTML。读图问题要求从德国埃森的标准差图里找出时间 0 到 10 内标准差最高的模型。 [v1.1 任务数据，查 capsule ID](../reference/CORE-Bench/dataset-v1.1/core_test.json)
- **评分。** 同一条任务的 `results` 保存了三次参考运行中的读图答案，均为 `SN`。v1.1 复评分脚本按问题键读取答案，普通字符串按不区分大小写的方式匹配，带 `fig` 的键计入读图正确数。 [v1.1 复评分脚本](../reference/CORE-Bench-Harness/prefect/regrade.py)

### SUPER · 运行 TextBox 摘要训练

- **任务。** 专家集第 2 行 `task_id=textbox` 的 `query` 要求用仓库的快速启动流程在 XSum 上训练并评估 BART-base。每个数据划分取前 10 条，只训练一轮，提交包含 `rouge-1`、`rouge-2`、`rouge-L`、`rouge-w-1.2` 的 JSON。 [专家集任务 JSONL](../reference/SUPER/dataset/tasks/expert.jsonl)
- **评分。** `answer` 保存四项参考值，其中 `rouge-1=16.95`、`rouge-L=14.68`。数值评分按字段比较，默认绝对误差须小于 0.01。该题的 `landmarks`（执行检查点）另外匹配轨迹里的训练结束和评估结果日志，单独报告命中率。 [专家集参考值与检查点](../reference/SUPER/dataset/tasks/expert.jsonl) · [评分器](../reference/SUPER/super/evaluate_dataset.py)

### BixBench · 用年龄做回归预测

- **任务。** 第 152 行 `question_id=bix-51-q1` 要求用随题数据做逻辑回归，只以年龄为预测变量，报告 65 岁时达到题中定义的部分缓解（PR）的预测概率。 [题目和样本字段](../reference/BixBench/dataset/BixBench.jsonl)
- **评分。** 本条的 `ideal="(0.38,0.40)"` 是参考区间，`eval_mode="range_verifier"` 指定区间评估。评分器把提交值转换为数值，检查它是否落在 0.38 到 0.40 之间，包含两端。 [评分器](../reference/BixBench/bixbench/graders.py)

### FrontierScience · 弱值放大与费舍尔信息

- **任务。** 研究集第 1 行，`task_group_id` 以 `222e24bf` 开头。`problem` 要求分析辅助量子系统怎样改变弱值放大的效率，对比相互作用后与后选择后的量子费舍尔信息，并给出推导和结论。 [研究集 JSONL](../reference/FrontierScience/research/test.jsonl)
- **评分。** 同一行 `answer` 存储的是按项分值和判定说明。其中背景理论项 1.5 分，弱耦合、辅助系统后选择、测量系统得到相应状态各占 0.5 分。费舍尔信息子项又将「比较两种状态下的信息量」和「定义效率因子」各计 0.25 分。 [该题评分文本](../reference/FrontierScience/research/test.jsonl)

### LAB-Bench · FigQA 行为实验读图

- **任务。** `FigQA` 公开 JSONL 第 1 行，题号以 `2eb086de` 开头。题目给出 `figs/030.jpg`，要求读图 D，判断三次刺激中哪组的平均冻结时间比例更高。 [题目记录](../reference/LAB-Bench/FigQA/figqa-v1-public.jsonl) · [配图](../reference/LAB-Bench/FigQA/figs/030.jpg)
- **评分。** `ideal` 保存的正确选项为 `Off epoch`（关闭时段），`distractors` 保存其余选项。评测器把提交选项与目标选项直接比较，并分别汇总全体题的正确率、作答题的正确率和作答覆盖率。 [评分实现](../reference/LAB-Bench/labbench/evaluator.py)

### Autonomous Science Bench · 搜索磁矫顽力峰

- **任务。** `coercivity-peak-search/instruction.md` 给出 604 个可选合金成分。每轮选 16 个，共 4 轮，寻找多个磁矫顽力峰。最后提交 `final_model.js`，为另外 307 个未开放测量的成分提供预测排序。 [任务说明](../reference/Autonomous-Science-Bench/tasks/materials/kusne-lab/coercivity-peak-search/instruction.md)
- **评分。** 发现分至少为 **0.60**，由覆盖最差的峰和所有峰的优质成分命中比例各贡献一半。留出集的 **NDCG@20 ≥ 0.65**，即前 20 位排名的质量达标，靠前位置权重更大。两项都通过才计为任务成功。 [该题验证器](../reference/Autonomous-Science-Bench/tasks/materials/kusne-lab/coercivity-peak-search/tests/test_outputs.py)

### EurekaBench · 从流量恢复流域参数

- **任务。** `hydrology/instruction.md` 要求用真实气象输入、带噪声的模拟流量和水文模拟器，提出如何从记录恢复 15 个流域参数的机制，并提交 `mechanism.py`，由 `recover(data)` 返回每条记录的参数。 [任务说明](../reference/EurekaBench/domains/geophysics/hydrology/instruction.md)
- **评分。** `rubric.yaml` 在留出集上检查归一化参数误差，以及用恢复参数预测未提供时段流量的 Nash–Sutcliffe 效率（水文预测拟合指标）。它还单独检查参数是否处在物理范围内，以及提交的机制能否解释为什么错误参数仍可能产生接近的流量。 [该题评分表](../reference/EurekaBench/domains/geophysics/hydrology/tests/rubric.yaml) · [预测评测脚本](../reference/EurekaBench/domains/geophysics/hydrology/tests/evaluate.py)

### MechHypoBench · 催化反应机理示例

- **任务。** 这里引用论文图 2 的作者示例。根据观测解释反应物浓度、催化剂表面状态、预处理和反应阶段如何共同影响产物选择性。公开论文提供了该示例和任务构造说明，尚未找到可引用的单题数据文件。 [论文图 2 和第 3.1 节](https://arxiv.org/html/2610.05197v1#S3.SS1)
- **评分。** 论文第 3.6 节从隐藏数据中选成对条件，每对只改变一个因素。独立解释器读取提交的假设，为响应下降、不变、上升给出概率。评分同时记录方向判对比例（MCA）和对真实方向的负对数似然（MCNLL，对自信的错误扣得更重）。 [论文第 3.6 节](https://arxiv.org/html/2610.05197v1#S3.SS6)

### ScienceWorld · 用温度计分类物体

- **任务。** 模拟器的 `TaskUseInstrumentThermometer.scala` 按变体生成题面，填入物体、位置、摄氏温度阈值和两个答案箱。题面要求找到温度计，测量目标物体，并按温度高于或低于阈值把它放进相应的箱子。 [题面生成与目标定义](../reference/ScienceWorld/simulator/src/main/scala/scienceworld/tasks/specifictasks/TaskUseInstrumentThermometer.scala)
- **评分。** 同一个任务将选中温度计、选中目标物、放进正确的箱子设为有序目标。最后一步直接读取模拟器里物体的温度和所在容器。通用 `GoalSequence`（目标序列）用已完成目标计算进度分，并累计相关可选动作的得分。 [温度与容器判定](../reference/ScienceWorld/simulator/src/main/scala/scienceworld/tasks/goals/specificgoals/GoalContainerByTemperature.scala) · [目标序列评分](../reference/ScienceWorld/simulator/src/main/scala/scienceworld/tasks/goals/Goal.scala)

### HyBioBench · 小鼠脑空间转录组注释

- **任务。** 官方 README 将「小鼠脑空间转录组注释」列为端到端题目之一。目前公开版本提供了任务名称和赛道归属，完整题面、数据构建脚本和验证器仍列在发布路线图上。 [官方任务表与发布路线图](../reference/HyBioBench/README.md)
- **评分。** README 公布了该赛道的通用通过规则。独立专家解给出基线，阈值公开描述为专家均值减去两个标准差，且主指标与每项生物学子指标需同时达标。当前公开仓库提供赛道规则，逐题评分表和验证器列在发布路线图上。 [官方评测说明](https://github.com/Tencent-Hunyuan/HyBioBench#benchmark-structure)

## AMS-02 电子能谱变硬题的设计样板

这道题同时要求比较两个谱形、估计谱形变化并解释统计结论。现有题面规定了真实数据和拟合口径，也给出了筛选后的精确条数、用什么库读表、优化步骤以及应写出的统计结论。可以在同一批数据和同一输出格式下做一份精简题面，验证这些提示拿掉后，能否仍得到可复现的科学结果。 [现有题面](../runs/20261124-184841-ams02-full-review/doi_10.1016_j.physrep.2020.09.003--10d8c32efa5f--electron-spectral-hardening/task/task_info.json) · [题面改进记录](../todo.md)

| 部分             | 建议写法或验收证据                                                                                                                                                                                                        |
| ---------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 研究目标与约定   | 用官方电子通量表比较单幂律和指定双区间幂律，估计谱折能量和谱指数变化。保留 `[20.04, 1400] GeV` 的拟合范围、模型定义、单位及 1% 完全相关系统误差的资料出处。固定数值参考时，随题给出足以确定误差处理口径的原始资料摘录。 |
| 留给解题者的判断 | 根据数据列与资料决定怎样取样、构造拟合统计量、选择优化方法并核验拟合。提交简短解释，说明自由谱折模型下拟合改善能支持什么结论，以及正式显著性检验还需要什么。                                                              |
| 可机读交付       | 保留 `results.json` 的 `E0`、`delta_gamma`、`chi2_two_region`、`chi2_single`、`delta_chi2`，公开定义字段和差值方向。另声明可执行分析入口。题面要求统计解释，并指定承载解释的文件。                            |
| 程序评分         | 分别检查谱折位置、指数变化和拟合改善是否接近参考值。检查两个卡方值有限且非负，差值与两项卡方的差一致。对采用固定数值口径的题，在隐藏测试里加入一组有明确预期的合法输入变体，验证程序确实用输入计算。                      |
| 科学评审         | 分别检查选择拟合区间的物理依据、1% 相关误差的处理及解释是否成立。把“把拟合改善直接换算成未经校准的显著性”列为核心结论错误，提前声明任务要求解释结论边界。                                                               |

能力标签继续按**一条证据对应一个得分点**。例如，正确估计 `E0` 评数据分析，用残差或独立拟合核验结果评工具使用，解释为何低能区受太阳调制影响评知识理解。文件可解析是提交条件。真正要考察先计划再分析时，用首个分析动作之前的可观察轨迹作证据。 [现有能力定义和轨迹规则](../sources/ResearchFactory/researchfactory/taskgen/tasks/researchclawbench/hep_protocol.md#two-level-scoring-checklist)

## 评分规则与评审校准

**保留加权分，完善现有通过规则。** 现有截断模型题的一份答卷得到 93 分。Judge 指出其正文把截断检验的结论写反，标为 `needs_review`（待复核），该答卷在批次报告中未被计为完全通过。评分清单应点名这类核心错误，扣除对应分值，并把关键结论和独立重跑纳入通过条件。 [截断模型题评审记录](../runs/20261130-192321-ams02-sage-a15-assessment/work/doi_10.1103_PhysRevLett.113.121101--b5401136f593--cutoff-model/judge/doi_10.1103_PhysRevLett.113.121101--b5401136f593--cutoff-model/judge_result.json) · [批次通过状态计算](../sources/ResearchFactory/researchfactory/taskgen/tasks/researchclawbench/hep_batch_report.py)

| 评分环节             | 规则                                                                                                                                                                                                                                 |
| -------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| 机器能明确判断的项目 | 由 `hep_evaluator.py`（确定性评分器）检查输出结构、数值、符号、公式恒等关系和跨字段一致性，例如卡方差值。容差在评测前根据测量精度与参考实现确定。多种合法方法得到不同结果时，题面明确用于复现的口径，或者把合法变体纳入评分。      |
| 需要科学判断的项目   | Judge 逐项提交通过与否、文件或轨迹证据和判定理由。对核心错误，先标出受影响的评分项和证据，再由程序决定通过状态。任何核心项证据模糊且影响结论时进入待复核。                                                                           |
| 最终汇总             | 记录加权分、经验证是否通过、待复核数和基础设施失败数。计算题须成功重跑并通过预先声明的核心检查，科学评审须通过。定性题按其预设的证据与核心科学标准判定。通过率用同一批计划题数作分母，并同时报告待复核和基础设施失败，便于解释缺失。 |

先从现有真实答卷中挑选正确、部分正确和含关键错误的案例，由物理评审逐项给出人工判定。至少纳入公式互相矛盾、正文结论与数值方向相反、各实验字段用同一答案占位这三种已出现的错误。另加一份用不同方法得到有效结果的答卷，检查模型会不会判错合法解法。固定同一批答卷比较新旧 Judge，优先看核心错误被判通过的次数、正确解法被判错的次数和人工复核量。 [HEP 改进记录](../todo.md) · [PaperBench 评审校准方法](https://github.com/openai/preparedness/tree/main/project/paperbench/paperbench/judge/judge_eval)

对比模型时固定题库版本、代理框架、工具权限和预算。除首次通过率外，记录同题重复运行的通过次数，以及解题、重跑、评审各阶段的耗时和模型用量。比较代理框架时固定模型。查看高分答卷时，抽查其代码与轨迹是否确实处理了数据。 [ScienceAgentBench](https://arxiv.org/abs/2410.05080) · [CORE-Bench v1.1](https://arxiv.org/abs/2606.26158)

## 容器化评估可以直接借鉴

| 参考实现                                | 可复用的设计                                                                                             | 对 HEP 的取舍                                                                                                                                                                                                                                                                                                                                                   |
| --------------------------------------- | -------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| **ScienceAgentBench**             | 每个任务使用独立容器，共用基础镜像。可指定题目、限制并发、缓存基础镜像，并跳过已完成的评测实例。         | 首批 AMS-02 计算题共用一套锁定的科学计算依赖，按题启动短生命周期容器。上游从代理提交中推断并安装依赖，HEP 可在出题时声明依赖并在构建时锁定，方便断网重跑。 [容器化说明](https://github.com/OSU-NLP-Group/ScienceAgentBench/blob/main/docs/20250110_docker/README.md) · [执行器](https://github.com/OSU-NLP-Group/ScienceAgentBench/tree/main/evaluation/harness) |
| **PaperBench**                    | 解题、在新环境复跑、科学评分分为三个阶段；评分可使用复跑日志和产物。                                     | 第一阶段接在 `hep_assessment.py` 的 `run_solver` 与数值评分之间。将每次 Solver 提交封存，在新容器里用公开数据再生成输出，评分器读取这份输出。 [运行架构和镜像入口](https://github.com/openai/preparedness/tree/main/project/paperbench)                                                                                                                      |
| **CORE-Bench / SUPER / BixBench** | CORE-Bench 按任务封装数据与代码，SUPER 可用 Docker 或远程运行环境，BixBench 提供预装依赖的交互分析环境。 | 形成稳定的每题输入输出约定后，再将同一执行入口接到远程调度。保留镜像摘要、题包指纹、原始日志与重跑产物，使本机与远程结果可对照。 [CORE-Bench](https://github.com/siegelz/core-bench) · [SUPER](https://github.com/allenai/super-benchmark) · [BixBench](https://github.com/Future-House/BixBench)                                                                |

```mermaid
flowchart LR
    A[公开题面 数据与提交约定] --> B[现有解题代理调用模型]
    B --> C[封存提交代码与原始产物]
    A --> D[新容器读取公开输入]
    C -->|提交代码| D
    D --> E[重跑产物 退出状态和日志]
    E --> F[可信评分进程执行数值检查]
    H[隐藏参考值和评分清单] --> F
    F --> G[科学评审与结果汇总]
    C --> G
```

**重跑容器的边界。** 只读挂载公开题包与提交代码，从每次运行独立的空目录收集本次生成的输出。容器关闭网络，使用非特权用户，限制 CPU、内存、进程数和运行时长。原始产物、隐藏答案、模型密钥、项目根目录和 Docker 控制接口留在重跑容器之外。可信评分进程只读取任务声明的常规输出文件，并用隐藏参考值校验。如需再次执行提交代码，交给同一隔离执行入口。 [Docker 只读挂载](https://docs.docker.com/engine/storage/bind-mounts/) · [断网配置](https://docs.docker.com/engine/network/drivers/none/) · [资源限制](https://docs.docker.com/engine/containers/resource_constraints/)

**镜像、失败与缓存。** 先采用 CPU 镜像，固定镜像摘要、平台架构、依赖和随机种子。单题记录输入指纹、提交指纹、镜像摘要、退出状态、耗时和产物指纹。缓存键包含此次重跑的全部版本，正式比较模型时按相同规则重跑。区分代码运行失败、资源超限、输出不合约和评测器故障。程序在失败位置保留日志，批次记录该题状态后可以继续其他题。纯定性题按原有文件与证据检查进入科学评审。

**下一阶段再隔离解题工具。** 首轮重跑可以全程断网，因为它只执行已提交的分析程序。正式把求解工具放进容器时，由宿主侧编排进程调用模型服务，容器内只执行分析命令并返回结果。这样可保留代理框架的模型调用能力，同时用运行环境落实当前题目对资料访问和工具使用的约定。 [HEP 代理运行位置](RCB_HEP_DEEPSEEK_HARNESS_DESIGN.md#运行位置) · [当前解题策略](../sources/ResearchFactory/researchfactory/taskgen/tasks/researchclawbench/hep_assessment.py)

## 三题试验与扩展条件

| 真实题目               | 试验要回答的问题                                   | 验收证据                                                                                                                                                                                                                                            |
| ---------------------- | -------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 电子能谱变硬           | 精简题面后，代理能否自行完成取数、拟合与结果检查？ | 同一模型、工具和预算比较原题与精简版。逐次保存输入、拟合诊断、代码、容器重跑结果和评分理由。两版均用预先冻结的参考答案与容差。                                                                                                                      |
| 截断模型               | 数值达标、结论反转的答卷能否被准确判为未通过？     | 用归档答卷复查命中的核心项和具体证据。再用经人工确认的正确解释测试，确保通过规则能接受有效解法。                                                                                                                                                    |
| 日质子通量短周期假设题 | 纯定性任务的科学评审能否沿用相同的状态与汇总方式？ | 用现有答卷检查两条竞争假设、区分它们的观测量和各自的证伪条件。记录核心错误、待复核与合法替代解释。 [现有题面](../runs/20261124-184841-ams02-full-review/doi_10.1103_PhysRevLett.127.271102--5b29371318da--hypothesis-generation/task/task_info.json) |

**试验的放行条件。** 先用真实参考代码与输入验证镜像、输入路径和产物读写，再运行模型生成的代码。正确的提交在两个新容器中重跑，核心检查结论一致，决策相关的数值在题目容差内。已知的结论反转答卷和固定答案的计算提交均无法通过核心检查。容器运行时缺少公开输入或环境启动失败时，报告能准确标出失败阶段。通过这些检查后，再从现有 v0.2 题集中扩样。首轮用同一批答卷定位问题，后续按论文分组留出未参与修改的题做验证。 [已有的预实验约定](HEP_AUTOMATION_ZH.md) · [假设题实评入口](../runs/20261130-192321-ams02-sage-a15-assessment/batch_report.json)
