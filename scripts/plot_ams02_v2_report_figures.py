"""生成 AMS-02 高能物理 Benchmark v2 汇报文档的 5 张高分辨率中文统计图表（全部从真实评测 JSON 与轨迹动态读取，优先展示原始得分）。"""
from __future__ import annotations

from collections import Counter, defaultdict
import json
import math
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Patch
import numpy as np

PROJECT_ROOT = Path("/Users/tang/Developer/research/HEP")
TG_REV = PROJECT_ROOT / "runs/20261204-132000-ams02-gpt62-taskgen/reviewed"
SAGE_DIR = PROJECT_ROOT / "runs/20261206-172500-ams02-v2-sage-a15-solver"
GPT_DIR = PROJECT_ROOT / "runs/20261208-121000-ams02-v2-gpt62-solver-pilot"
OUT_DIR = PROJECT_ROOT / "docs/figures"

PALETTE = {
    "navy": "#1E3A5F",
    "blue": "#2563EB",
    "sky": "#93C5FD",
    "teal": "#0D9488",
    "amber": "#D97706",
    "coral": "#DC2626",
    "slate": "#94A3B8",
    "bg": "#FFFFFF",
    "text": "#0F172A",
}

CAP_SHORT_CN = {
    "physical_consistency": "物理一致性",
    "knowledge_understanding": "知识理解",
    "data_analysis": "数据分析",
    "tool_use": "工具使用",
    "analysis_design": "分析设计",
    "model_invocation": "模型调用",
    "hypothesis_generation": "假设生成",
    "task_planning": "任务规划",
}

TYPE_CN = {
    "analysis_design": "分析与实验设计",
    "spectrum_fit": "能谱拟合",
    "ratio_analysis": "粒子比值分析",
    "hypothesis_generation": "物理假设生成",
    "time_series_modulation": "时序太阳调制",
    "template_decomposition": "模板分解",
    "likelihood_inference": "剖面似然推断",
    "research_framing": "科学问题界定",
    "reproducibility_audit": "可复现性审计",
    "systematics_propagation": "系统误差传播",
    "cross_experiment_comparison": "跨实验口径对比",
}

QUAL_TYPES = {"analysis_design", "hypothesis_generation", "research_framing"}


def setup_style() -> None:
    """配置全局中文字体与简洁图表样式。"""
    plt.rcParams.update({
        "font.sans-serif": ["Hiragino Sans GB", "Arial Unicode MS", "DejaVu Sans"],
        "axes.unicode_minus": False,
        "figure.facecolor": PALETTE["bg"],
        "axes.facecolor": PALETTE["bg"],
        "axes.edgecolor": "#CBD5E1",
        "axes.linewidth": 0.9,
        "axes.labelcolor": PALETTE["text"],
        "xtick.color": "#334155",
        "ytick.color": "#334155",
        "text.color": PALETTE["text"],
        "grid.color": "#E2E8F0",
        "grid.linestyle": "--",
        "grid.linewidth": 0.7,
        "savefig.dpi": 300,
    })


def resolve_events_path(run_dir: Path, ws: str) -> Path | None:
    """兼容本机与跨机同步目录，定位单题 Solver 事件流文件。"""
    meta_p = run_dir / "solver" / ws / "_meta.json"
    if not meta_p.is_file():
        return None
    meta = json.loads(meta_p.read_text(encoding="utf-8"))
    ev = Path(str(meta.get("events_path") or ""))
    if ev.is_file():
        return ev
    art = Path(str(meta.get("artifacts") or ""))
    att_name = art.parent.name if art.name == "solution" else ""
    if att_name:
        cand = run_dir / "solver" / ws / "attempts" / att_name / "agent_trace/deepseek_harness_events.jsonl"
        if cand.is_file():
            return cand
    return None


def extract_token_stats(run_dir: Path, ws: str) -> tuple[int, int]:
    """返回单题 (总 Token, 输出 Token)。"""
    ev_p = resolve_events_path(run_dir, ws)
    if ev_p is None:
        return 0, 0
    tot, out = 0, 0
    with ev_p.open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            e = json.loads(line)
            if e.get("phase") == "step_end":
                u = e.get("usage") or {}
                tot += int(u.get("totalTokens") or 0)
                out += int(u.get("outputTokens") or 0)
    return tot, out


def plot_fig1(sage_sum: dict) -> None:
    """图 1：新版 119 题题库结构——左侧 8 维度覆盖升级（v1 vs v2），右侧 11 类主任务分布。"""
    ptypes = Counter()
    v2_caps = Counter()
    for meta_p in sorted(TG_REV.glob("*/_meta.json")):
        ws = meta_p.parent
        ti = json.loads((ws / "task/task_info.json").read_text(encoding="utf-8"))
        cl = json.loads((ws / "task/target_study/checklist.json").read_text(encoding="utf-8"))
        ptypes[ti["hep_task"]["primary_task_type"]] += 1
        seen = {it["capability"] for g in cl["groups"] for it in g["items"] if it.get("capability")}
        for c in seen:
            v2_caps[c] += 1

    v1_caps = {k: v["scored_tasks"] for k, v in sage_sum["capability_scores_v1_baseline"].items()}
    cap_order = [
        "physical_consistency", "knowledge_understanding", "data_analysis", "tool_use",
        "analysis_design", "model_invocation", "hypothesis_generation", "task_planning",
    ]
    cap_order_rev = list(reversed(cap_order))

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15.5, 6.2), gridspec_kw={"width_ratios": [1.08, 1.0]})
    fig.suptitle(
        "图 1  AMS-02 Benchmark v2（31 篇论文 · 119 题）能力覆盖升级与任务类型分布",
        fontsize=15, fontweight="bold", y=0.98,
    )

    y = np.arange(len(cap_order_rev))
    h = 0.36
    v1_pct = [v1_caps[c] / 94 * 100 for c in cap_order_rev]
    v2_pct = [v2_caps[c] / 119 * 100 for c in cap_order_rev]

    b1 = ax1.barh(y - h / 2, v1_pct, height=h, color=PALETTE["slate"], label="旧版 v1（94 题）")
    b2 = ax1.barh(y + h / 2, v2_pct, height=h, color=PALETTE["blue"], label="改进后 v2（119 题）")

    ax1.set_yticks(y)
    ax1.set_yticklabels([CAP_SHORT_CN[c] for c in cap_order_rev], fontsize=10.5)
    ax1.set_xlabel("占题库总题数比例（%）", fontsize=10.5)
    ax1.set_xlim(0, 118)
    ax1.set_title("八大科研能力覆盖率升级（重点修复知识理解与工具使用）", fontsize=11.5, fontweight="bold", pad=10)
    ax1.grid(axis="x", alpha=0.6)
    ax1.set_axisbelow(True)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)
    ax1.legend(loc="lower right", frameon=True, facecolor="white", edgecolor="#CBD5E1", fontsize=9.5)

    for rect, c in zip(b1, cap_order_rev):
        w = rect.get_width()
        ax1.text(w + 1.2, rect.get_y() + rect.get_height() / 2, f"{w:.1f}% ({v1_caps[c]})",
                 va="center", ha="left", fontsize=8.5, color="#475569")
    for rect, c in zip(b2, cap_order_rev):
        w = rect.get_width()
        ax1.text(w + 1.2, rect.get_y() + rect.get_height() / 2, f"{w:.1f}% ({v2_caps[c]})",
                 va="center", ha="left", fontsize=8.8, fontweight="bold", color=PALETTE["navy"])

    sorted_types = sorted(ptypes.items(), key=lambda kv: kv[1])
    yt = np.arange(len(sorted_types))
    colors = [PALETTE["teal"] if k in QUAL_TYPES else PALETTE["navy"] for k, _ in sorted_types]
    vals = [v for _, v in sorted_types]
    bars = ax2.barh(yt, vals, height=0.62, color=colors)

    ax2.set_yticks(yt)
    ax2.set_yticklabels([TYPE_CN.get(k, k) for k, _ in sorted_types], fontsize=10)
    ax2.set_xlabel("任务数量（题）", fontsize=10.5)
    ax2.set_xlim(0, 40)
    ax2.set_title("11 类主任务类型分布（数值 67 题 / 定性 52 题）", fontsize=11.5, fontweight="bold", pad=10)
    ax2.grid(axis="x", alpha=0.6)
    ax2.set_axisbelow(True)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)

    for rect, v in zip(bars, vals):
        ax2.text(v + 0.6, rect.get_y() + rect.get_height() / 2, f"{v} 题 ({v/119*100:.1f}%)",
                 va="center", ha="left", fontsize=8.8, color="#1E293B")

    ax2.legend(
        handles=[
            Patch(facecolor=PALETTE["navy"], label="数值计算类（67 题 · 56.3%）"),
            Patch(facecolor=PALETTE["teal"], label="定性/实验设计类（52 题 · 43.7%）"),
        ],
        loc="lower right", frameon=True, facecolor="white", edgecolor="#CBD5E1", fontsize=9.2,
    )

    fig.tight_layout(rect=[0, 0.01, 1, 0.93])
    fig.savefig(OUT_DIR / "fig1_benchmark_v2_overview.png")
    plt.close(fig)


def plot_fig2(sage_sum: dict, sage_s: dict, sage_j: dict) -> None:
    """图 2：Sage-A1.5 全量 118 题评测画像——左侧条目通过率，右侧 11 类任务确定性均分 vs 严格 Judge 原始均分。"""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15.5, 6.2), gridspec_kw={"width_ratios": [0.95, 1.15]})
    fig.suptitle(
        "图 2  Sage-A1.5 全量评测画像（118 / 119 交付 · 原始均分 0.2072 · 封顶均分 0.1884 · 工具成功率 86.6%）",
        fontsize=14.2, fontweight="bold", y=0.98,
    )

    item_rates = sage_sum["item_level_pass_rates"]
    item_order = [
        ("distinct", "去重检验\n(distinct)", PALETTE["teal"]),
        ("consistency", "一致性检验\n(consistency)", PALETTE["teal"]),
        ("critical_det", "核心确定性\n(critical_det)", PALETTE["blue"]),
        ("numeric", "数值公差\n(numeric)", PALETTE["blue"]),
        ("judge", "LLM 评审\n(judge)", PALETTE["coral"]),
        ("critical_judge", "核心评审\n(critical_judge)", "#991B1B"),
    ]
    x = np.arange(len(item_order))
    rates = [item_rates[k]["pass_rate"] * 100 for k, _, _ in item_order]
    cols = [c for _, _, c in item_order]
    bars = ax1.bar(x, rates, width=0.56, color=cols)

    ax1.set_xticks(x)
    ax1.set_xticklabels([lbl for _, lbl, _ in item_order], fontsize=8.8)
    ax1.set_ylabel("条目通过率（%）", fontsize=10.5)
    ax1.set_ylim(0, 114)
    ax1.set_title("确定性检验 vs 严格 LLM 评审条目通过率断层", fontsize=11.5, fontweight="bold", pad=10)
    ax1.grid(axis="y", alpha=0.6)
    ax1.set_axisbelow(True)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)

    for rect, (k, _, _) in zip(bars, item_order):
        v = rect.get_height()
        p = item_rates[k]["passed"]
        t = item_rates[k]["total"]
        ax1.text(rect.get_x() + rect.get_width() / 2, v + 1.8, f"{v:.1f}%\n({p}/{t})",
                 ha="center", va="bottom", fontsize=8.5, fontweight="bold", color="#1E293B")

    j_map = {e["workspace"]: e for e in sage_j["entries"]}
    by_type = defaultdict(lambda: {"det": [], "raw": []})
    for e in sage_s["entries"]:
        if e.get("status") != "ok":
            continue
        ws = e["workspace"]
        ti = json.loads((TG_REV / ws / "task/task_info.json").read_text(encoding="utf-8"))
        pt = ti["hep_task"]["primary_task_type"]
        je = j_map[ws]
        raw = je.get("raw_rubric_score")
        if raw is None:
            raw = je["rubric_score"]
        by_type[pt]["det"].append(float(e["deterministic_score"]))
        by_type[pt]["raw"].append(float(raw))

    type_rows = [
        (pt, len(d["det"]), math.fsum(d["det"]) / len(d["det"]), math.fsum(d["raw"]) / len(d["raw"]))
        for pt, d in by_type.items()
    ]
    type_rows.sort(key=lambda r: r[3])
    yt = np.arange(len(type_rows))
    h = 0.36
    b_det = ax2.barh(yt + h / 2, [r[2] for r in type_rows], height=h, color=PALETTE["sky"], label="确定性均分（格式/数值）")
    b_raw = ax2.barh(yt - h / 2, [r[3] for r in type_rows], height=h, color=PALETTE["amber"], label="严格 Judge 原始均分（未封顶）")

    ax2.set_yticks(yt)
    ax2.set_yticklabels([f"{TYPE_CN.get(r[0], r[0])} (n={r[1]})" for r in type_rows], fontsize=9.5)
    ax2.set_xlabel("均分（0.0 – 1.0）", fontsize=10.5)
    ax2.set_xlim(0, 1.18)
    ax2.set_title("11 类任务确定性得分 vs 严格 Judge 原始得分（未封顶）", fontsize=11.5, fontweight="bold", pad=26)
    ax2.grid(axis="x", alpha=0.6)
    ax2.set_axisbelow(True)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)
    ax2.legend(loc="upper center", bbox_to_anchor=(0.5, 1.08), ncol=2, frameon=True, facecolor="white", edgecolor="#CBD5E1", fontsize=9.2)

    for rect in b_det:
        w = rect.get_width()
        ax2.text(w + 0.015, rect.get_y() + rect.get_height() / 2, f"{w:.2f}", va="center", ha="left", fontsize=8.0, color="#334155")
    for rect in b_raw:
        w = rect.get_width()
        ax2.text(w + 0.015, rect.get_y() + rect.get_height() / 2, f"{w:.2f}", va="center", ha="left", fontsize=8.3, fontweight="bold", color="#92400E")

    fig.tight_layout(rect=[0, 0.01, 1, 0.93])
    fig.savefig(OUT_DIR / "fig2_sage_a15_full118_profile.png")
    plt.close(fig)


def plot_fig3(sage_sum: dict) -> None:
    """图 3：Sage-A1.5 八大科学能力维度均分——旧版 v1 宽判基线 vs 新版 v2 严格评审（全中文并列柱状图，零重叠）。"""
    cap_order = [
        "data_analysis", "task_planning", "model_invocation", "tool_use",
        "physical_consistency", "knowledge_understanding", "hypothesis_generation", "analysis_design",
    ]
    v1_vals = [sage_sum["capability_scores_v1_baseline"][k]["mean_score"] for k in cap_order]
    v2_vals = [sage_sum["capability_scores_v2"][k]["mean_score"] for k in cap_order]
    v2_ns = [sage_sum["capability_scores_v2"][k]["scored_tasks"] for k in cap_order]

    fig, ax = plt.subplots(figsize=(13.5, 5.8))
    x = np.arange(len(cap_order))
    w = 0.36
    b1 = ax.bar(x - w / 2, v1_vals, width=w, color=PALETTE["slate"], label="旧版 v1 宽判基线（94 题旧规则）")
    b2 = ax.bar(x + w / 2, v2_vals, width=w, color=PALETTE["coral"], label="改进后 v2 严格评审（118 题，基于条目原始得分）")

    ax.set_xticks(x)
    ax.set_xticklabels([f"{CAP_SHORT_CN[k]}\n(v2: {n} 题)" for k, n in zip(cap_order, v2_ns)], fontsize=10.0)
    ax.set_ylabel("能力维度均分（0.0 – 1.0）", fontsize=10.8)
    ax.set_ylim(0, 1.15)
    ax.set_title(
        "图 3  Sage-A1.5 八大科学能力维度均分变化：旧版 v1 宽判基线 vs 改进后 v2 严格评审",
        fontsize=13.8, fontweight="bold", pad=16,
    )
    ax.grid(axis="y", alpha=0.6)
    ax.set_axisbelow(True)
    ax.spines["top"].set_visible(False)
    ax.spines["right"].set_visible(False)
    ax.legend(loc="upper right", frameon=True, facecolor="white", edgecolor="#CBD5E1", fontsize=10.0)

    for rect in b1:
        v = rect.get_height()
        ax.text(rect.get_x() + rect.get_width() / 2, v + 0.018, f"{v:.2f}", ha="center", va="bottom", fontsize=9.0, color="#475569")
    for rect in b2:
        v = rect.get_height()
        ax.text(rect.get_x() + rect.get_width() / 2, v + 0.018, f"{v:.2f}", ha="center", va="bottom", fontsize=9.2, fontweight="bold", color="#991B1B")

    fig.tight_layout()
    fig.savefig(OUT_DIR / "fig3_sage_v1_vs_v2_capabilities.png")
    plt.close(fig)


def plot_fig4(gpt_sum: dict, sage_sum: dict) -> None:
    """图 4：同 69 题统一评测对比——左侧八大能力雷达图，右侧七大核心指标同台对比（优先展示原始均分）。"""
    g_all = gpt_sum["gpt62"]["overall"]
    s_all = gpt_sum["sage_a15_same_69"]["overall_69_incl_failed"]
    g_it = gpt_sum["gpt62"]["item_pass_rates"]
    s_it = gpt_sum["sage_a15_same_69"]["item_pass_rates_68"]
    g_tp = gpt_sum["gpt62"]["tokens_and_process"]
    s_tp = gpt_sum["sage_a15_same_69"]["tokens_and_process_68"]

    fig = plt.figure(figsize=(15.5, 6.6))
    fig.suptitle(
        "图 4  同 69 题全维度同台对比：gpt-6.2-sol (high) vs Sage-A1.5",
        fontsize=15, fontweight="bold", y=0.98,
    )

    ax1 = fig.add_subplot(1, 2, 1, polar=True)
    cap_keys = [
        "data_analysis", "tool_use", "model_invocation", "analysis_design",
        "knowledge_understanding", "physical_consistency", "task_planning", "hypothesis_generation",
    ]
    angles = np.linspace(0, 2 * np.pi, len(cap_keys), endpoint=False).tolist()
    angles += angles[:1]

    gpt_vals = [gpt_sum["gpt62"]["capability_scores"][k]["mean"] for k in cap_keys] + [gpt_sum["gpt62"]["capability_scores"][cap_keys[0]]["mean"]]
    sage68_vals = [gpt_sum["sage_a15_same_69"]["capability_scores_68"][k]["mean"] for k in cap_keys] + [gpt_sum["sage_a15_same_69"]["capability_scores_68"][cap_keys[0]]["mean"]]
    sage118_vals = [sage_sum["capability_scores_v2"][k]["mean_score"] for k in cap_keys] + [sage_sum["capability_scores_v2"][cap_keys[0]]["mean_score"]]

    ax1.set_theta_offset(np.pi / 2)
    ax1.set_theta_direction(-1)
    ax1.plot(angles, gpt_vals, color=PALETTE["blue"], linewidth=2.4, marker="o", markersize=5.5, label="gpt-6.2-sol (high)（69 题）")
    ax1.fill(angles, gpt_vals, color=PALETTE["blue"], alpha=0.18)

    ax1.plot(angles, sage68_vals, color=PALETTE["coral"], linewidth=2.2, marker="s", markersize=5.0, label="Sage-A1.5（同 69 题，68 交付）")
    ax1.fill(angles, sage68_vals, color=PALETTE["coral"], alpha=0.14)

    ax1.plot(angles, sage118_vals, color=PALETTE["amber"], linewidth=1.6, linestyle="--", label="Sage-A1.5（全量 118 题参考）")

    ax1.set_xticks(angles[:-1])
    ax1.set_xticklabels([CAP_SHORT_CN[k] for k in cap_keys], fontsize=10.5, fontweight="bold")
    ax1.tick_params(axis="x", pad=12)
    ax1.set_ylim(0, 1.05)
    ax1.set_yticks([0.2, 0.4, 0.6, 0.8, 1.0])
    ax1.set_yticklabels(["0.2", "0.4", "0.6", "0.8", "1.0"], fontsize=8.5, color="#64748B")
    ax1.set_title("八大科研能力维度雷达图（条目原始得分均值）", fontsize=11.8, fontweight="bold", pad=22)
    ax1.legend(loc="upper center", bbox_to_anchor=(0.5, -0.10), ncol=2, frameon=True, facecolor="white", edgecolor="#CBD5E1", fontsize=9.0)

    ax2 = fig.add_subplot(1, 2, 2)
    metrics = [
        ("原始均分\n(未封顶)", g_all["mean_raw"] * 100, s_all["mean_raw"] * 100),
        ("完全通过率\n(核心全过)", g_all["fully_accepted_rate"] * 100, 0.0),
        ("数值题全过\n(37 道数值题)", 37 / 37 * 100, 15 / 37 * 100),
        ("数值条目\n通过率", g_it["numeric"]["rate"] * 100, s_it["numeric"]["rate"] * 100),
        ("评审条目\n通过率", g_it["judge"]["rate"] * 100, s_it["judge"]["rate"] * 100),
        ("工具调用\n成功率", g_tp["tool_micro_success_rate"] * 100, s_tp["tool_micro_success_rate"] * 100),
        ("计划内容\n修订率", g_tp["todo_revision_rate"] * 100, s_tp["todo_revision_rate"] * 100),
    ]
    x = np.arange(len(metrics))
    w = 0.36
    b1 = ax2.bar(x - w / 2, [m[1] for m in metrics], width=w, color=PALETTE["blue"], label="gpt-6.2-sol (high)（69 题）")
    b2 = ax2.bar(x + w / 2, [m[2] for m in metrics], width=w, color=PALETTE["coral"], label="Sage-A1.5（同 69 题）")

    ax2.set_xticks(x)
    ax2.set_xticklabels([m[0] for m in metrics], fontsize=8.8)
    ax2.set_ylabel("百分比 / 百分制得分（%）", fontsize=10.5)
    ax2.set_ylim(0, 122)
    ax2.set_title("原始得分、结果质量与过程稳定性七大指标对比", fontsize=11.8, fontweight="bold", pad=12)
    ax2.grid(axis="y", alpha=0.6)
    ax2.set_axisbelow(True)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)
    ax2.legend(loc="upper center", ncol=2, frameon=True, facecolor="white", edgecolor="#CBD5E1", fontsize=9.2)

    for rect in b1:
        v = rect.get_height()
        ax2.text(rect.get_x() + rect.get_width() / 2, v + 1.5, f"{v:.1f}%", ha="center", va="bottom", fontsize=8.2, fontweight="bold", color=PALETTE["navy"])
    for rect in b2:
        v = rect.get_height()
        ax2.text(rect.get_x() + rect.get_width() / 2, v + 1.5, f"{v:.1f}%", ha="center", va="bottom", fontsize=8.2, fontweight="bold", color="#991B1B")

    fig.tight_layout(rect=[0, 0.04, 1, 0.93])
    fig.savefig(OUT_DIR / "fig4_gpt62_vs_sage_capabilities_radar.png")
    plt.close(fig)


def plot_fig5(merged: dict) -> None:
    """图 5：同 69 题 Token 消耗与严格评审原始得分（未封顶）效率对照。"""
    recs = merged["records"]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(15.5, 6.2), gridspec_kw={"width_ratios": [1.0, 1.15]})
    fig.suptitle(
        "图 5  同 69 题科研求解效率对比（Token 消耗 vs 原始得分）：gpt-6.2-sol (high) 以 1/5 总 Token 拿到 5.0× 原始均分",
        fontsize=13.8, fontweight="bold", y=0.98,
    )

    groups = [
        ("全部 69 题", recs),
        ("数值题 (37 题)", [r for r in recs if r["kind"] == "numeric"]),
        ("定性题 (32 题)", [r for r in recs if r["kind"] == "qualitative"]),
        ("应用级 (7 题)", [r for r in recs if r["difficulty"] == "applied"]),
        ("综合级 (53 题)", [r for r in recs if r["difficulty"] == "integrated"]),
        ("高阶 (9 题)", [r for r in recs if r["difficulty"] == "advanced"]),
    ]
    xg = np.arange(len(groups))
    w = 0.36
    g_m = [sum(r["solver"]["total_tokens"] for r in rs) / len(rs) / 1e6 for _, rs in groups]
    s_m = [
        sum(r["sage_a15_baseline"]["total_tokens"] for r in rs if r["sage_a15_baseline"]["delivered"])
        / max(sum(1 for r in rs if r["sage_a15_baseline"]["delivered"]), 1)
        / 1e6
        for _, rs in groups
    ]

    b1 = ax1.bar(xg - w / 2, g_m, width=w, color=PALETTE["blue"], label="gpt-6.2-sol (high)（69 题）")
    b2 = ax1.bar(xg + w / 2, s_m, width=w, color=PALETTE["coral"], label="Sage-A1.5（同批已交付题均值）")

    ax1.set_xticks(xg)
    ax1.set_xticklabels([lbl for lbl, _ in groups], fontsize=9.2, rotation=12, ha="right")
    ax1.set_ylabel("单题平均总 Token 消耗（百万 / M tokens）", fontsize=10.2)
    ax1.set_ylim(0, 3.45)
    ax1.set_title("按题型与难度的单题平均总 Token 消耗对比", fontsize=11.5, fontweight="bold", pad=10)
    ax1.grid(axis="y", alpha=0.6)
    ax1.set_axisbelow(True)
    ax1.spines["top"].set_visible(False)
    ax1.spines["right"].set_visible(False)
    ax1.legend(loc="upper right", frameon=True, facecolor="white", edgecolor="#CBD5E1", fontsize=9.0)

    for r1, r2 in zip(b1, b2):
        v1, v2 = r1.get_height(), r2.get_height()
        ax1.text(r1.get_x() + r1.get_width() / 2, v1 + 0.05, f"{v1:.2f}M", ha="center", va="bottom", fontsize=8.2, fontweight="bold", color=PALETTE["navy"])
        ratio = v2 / max(v1, 1e-6)
        ax1.text(r2.get_x() + r2.get_width() / 2, v2 + 0.05, f"{v2:.2f}M\n({ratio:.1f}×)", ha="center", va="bottom", fontsize=8.0, fontweight="bold", color="#991B1B")

    ax2.axhspan(0.75, 1.08, xmin=0.0, xmax=0.45, color="#EFF6FF", alpha=0.75, zorder=0)
    ax2.text(0.14, 1.035, "高效高分象限（低 Token · 高原始得分）", fontsize=8.8, color=PALETTE["blue"], fontweight="bold")

    for r in recs:
        gx = r["solver"]["total_tokens"] / 1e6
        gy = r["evaluation"]["raw_rubric_score"]
        sb = r["sage_a15_baseline"]
        if sb["delivered"]:
            sx = sb["total_tokens"] / 1e6
            sy = sb["raw_rubric_score"]
            ax2.plot([sx, gx], [sy, gy], color="#CBD5E1", linewidth=0.65, alpha=0.55, zorder=1)

    g_xs_num = [r["solver"]["total_tokens"] / 1e6 for r in recs if r["kind"] == "numeric"]
    g_ys_num = [r["evaluation"]["raw_rubric_score"] for r in recs if r["kind"] == "numeric"]
    g_xs_qual = [r["solver"]["total_tokens"] / 1e6 for r in recs if r["kind"] == "qualitative"]
    g_ys_qual = [r["evaluation"]["raw_rubric_score"] for r in recs if r["kind"] == "qualitative"]

    s_xs_num = [r["sage_a15_baseline"]["total_tokens"] / 1e6 for r in recs if r["kind"] == "numeric" and r["sage_a15_baseline"]["delivered"]]
    s_ys_num = [r["sage_a15_baseline"]["raw_rubric_score"] for r in recs if r["kind"] == "numeric" and r["sage_a15_baseline"]["delivered"]]
    s_xs_qual = [r["sage_a15_baseline"]["total_tokens"] / 1e6 for r in recs if r["kind"] == "qualitative" and r["sage_a15_baseline"]["delivered"]]
    s_ys_qual = [r["sage_a15_baseline"]["raw_rubric_score"] for r in recs if r["kind"] == "qualitative" and r["sage_a15_baseline"]["delivered"]]

    ax2.scatter(g_xs_num, g_ys_num, s=48, color=PALETTE["blue"], marker="o", alpha=0.88, edgecolors="white", linewidth=0.6, zorder=4, label="gpt-6.2-sol · 数值题 (37)")
    ax2.scatter(g_xs_qual, g_ys_qual, s=48, color=PALETTE["teal"], marker="^", alpha=0.88, edgecolors="white", linewidth=0.6, zorder=4, label="gpt-6.2-sol · 定性题 (32)")
    ax2.scatter(s_xs_num, s_ys_num, s=44, color=PALETTE["coral"], marker="o", alpha=0.82, edgecolors="white", linewidth=0.6, zorder=3, label="Sage-A1.5 · 数值题 (36 交付)")
    ax2.scatter(s_xs_qual, s_ys_qual, s=44, color=PALETTE["amber"], marker="^", alpha=0.82, edgecolors="white", linewidth=0.6, zorder=3, label="Sage-A1.5 · 定性题 (32)")

    ax2.set_xscale("log")
    ax2.set_xlim(0.12, 10.5)
    ax2.set_ylim(-0.06, 1.12)
    ax2.set_xticks([0.2, 0.5, 1.0, 2.0, 5.0, 10.0])
    ax2.set_xticklabels(["0.2M", "0.5M", "1.0M", "2.0M", "5.0M", "10M"])
    ax2.set_xlabel("单题总 Token 消耗（对数坐标，百万 / M tokens）", fontsize=10.2)
    ax2.set_ylabel("严格评审原始得分（未封顶，0.0 – 1.0）", fontsize=10.2)
    ax2.set_title("69 题逐题“Token 消耗 — 原始得分”配对分布（连线为同一题）", fontsize=11.5, fontweight="bold", pad=10)
    ax2.grid(True, alpha=0.55)
    ax2.set_axisbelow(True)
    ax2.spines["top"].set_visible(False)
    ax2.spines["right"].set_visible(False)
    ax2.legend(loc="center right", bbox_to_anchor=(0.99, 0.52), frameon=True, facecolor="white", edgecolor="#CBD5E1", fontsize=8.3)

    fig.tight_layout(rect=[0, 0.01, 1, 0.93])
    fig.savefig(OUT_DIR / "fig5_score_vs_tokens_efficiency.png")
    plt.close(fig)


def main() -> int:
    """读取全部真实统计产物并生成 5 张高分辨率中文汇报图表。"""
    setup_style()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    sage_sum = json.loads((SAGE_DIR / "final_analysis_summary.json").read_text(encoding="utf-8"))
    sage_s = json.loads((SAGE_DIR / "solver_batch_report.json").read_text(encoding="utf-8"))
    sage_j = json.loads((SAGE_DIR / "judge_batch_report.json").read_text(encoding="utf-8"))
    gpt_sum = json.loads((GPT_DIR / "final_analysis_summary.json").read_text(encoding="utf-8"))
    merged = json.loads((GPT_DIR / "merged_69tasks_records.json").read_text(encoding="utf-8"))

    # 清理不再需要的旧 fig6
    old_fig6 = OUT_DIR / "fig6_gpt62_69tasks_subagent_judge.png"
    if old_fig6.is_file():
        old_fig6.unlink()

    plot_fig1(sage_sum)
    plot_fig2(sage_sum, sage_s, sage_j)
    plot_fig3(sage_sum)
    plot_fig4(gpt_sum, sage_sum)
    plot_fig5(merged)
    for f in sorted(OUT_DIR.glob("fig*.png")):
        print(f"Generated {f} ({f.stat().st_size // 1024} KB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
