"""只读取第三轮汇总生成记录，不查看内部验证或报告逐题内容。"""
import json
from collections import defaultdict
from eval.pack_iter3 import OUT, ROOT, questions
from eval.e5_pack import article

STAGES = {"policy": "关闭过拟合规则", "large-policy": "较大向量完整依据包", "rerank": "重排与分数阈值", "structure": "父子结构规范化",
          "diversity": "按小节去重", "cases": "案例事实相似度"}
TYPES = {"case": "案例", "multi_hop": "多跳", "penalty": "罚则", "requirement": "要求",
         "scope": "适用范围", "temporal": "时效", "threshold": "数值", "unanswerable": "不可答"}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def metrics(data, splits):
    rows = [data["子集"][s]["总体"] for s in splits]
    counts = [sum(len({article(a) for a in q["anchors"]}) for q in questions(s)) for s in splits]
    n = sum(r["题数"] for r in rows)
    return (sum(r["依据全中率"]*r["题数"] for r in rows)/n,
            sum(r["必须写覆盖率"]*count for r, count in zip(rows, counts))/sum(counts),
            sum(r["包平均字符"]*r["题数"] for r in rows)/n)


def model_summary(model, splits, stage="frozen"):
    rows = [read(OUT/"online"/stage/model/s/"summary.json")["双评审"]["总体"] for s in splits]
    keys = ("原口径正确题数", "原口径分母", "复核一致部分正确题数", "复核一致部分分母", "争议数", "初次一致题数", "复核一致题数", "一致率分母")
    return {k: sum(row[k] for row in rows) for k in keys}


def format_scores(row):
    a, n, b, m = (row[k] for k in ("原口径正确题数", "原口径分母", "复核一致部分正确题数", "复核一致部分分母"))
    return f"{a}/{n}（{a/n:.5f}） | {b}/{m}（{b/m:.5f}）" if m else f"{a}/{n}（{a/n:.5f}） | 无一致样本"


def main():
    frozen = read(OUT/"freeze.json")
    stop = read(OUT/"stop-decision.json")
    benchmark = read(OUT/"rerank-benchmark.json")
    lines = ["\n\n### 第三轮冻结结果\n", f"冻结实现与配置见 [冻结记录](../eval/results/iter3/freeze.json)，选择 `{stop['选定']}`。停止判断只使用内部汇总，连续无提高次数为 {stop['连续无提高']}；未继续运行的备选为 {', '.join(stop['未继续运行']) or '无'}。未运行项不宣称验证通过。\n",
             "下表每格为“依据全中率 / 必须写覆盖率 / 包平均字符”。调参合并100题；内部验证60题仍非干净留出集。覆盖运行使用实验缓存，表内运行时间不作为部署延迟。\n",
             "| 配置 | 调参100 | 内部验证60 |", "|---|---:|---:|"]
    baseline = read(OUT/"ablation/baseline.json")
    values = [f"{a:.5f} / {b:.5f} / {c:.1f}" for a,b,c in
              (metrics(baseline, ["tune", "old40"]), metrics(baseline, ["internal"]))]
    lines.append(f"| 原规则全开基线 | {values[0]} | {values[1]} |")
    for name in ("policy", "large-policy", "rerank", "structure", "diversity", "cases"):
        path = OUT/"stages"/(name+".json")
        if path.exists():
            data = read(path)
            values = [" / ".join((f"{a:.5f}", f"{b:.5f}", f"{c:.1f}")) for a,b,c in (metrics(data,["tune","old40"]), metrics(data,["internal"]))]
            lines.append(f"| {STAGES[name]} | {values[0]} | {values[1]} |")
        else:
            lines.append(f"| {STAGES[name]} | 触发停止条件，未运行 | 未运行 |")
    lines += ["\n### 向量候选召回与成本\n", "此处只统计非案例、非不可答题：调参新题60、内部40、旧开发34。比较前60个候选的全中率，不能直接当作完整依据包或回答正确率。\n",
              "| 模型 | 调参新60全中 | 内部40全中 | 旧开发34全中 | 索引秒数 | 内部查询平均秒数 |", "|---|---:|---:|---:|---:|---:|"]
    for path in sorted((OUT/"vectors").glob("*.json")):
        data = read(path)
        values = [data["子集"][s]["召回"]["60"]["全中率"] for s in ("tune","internal","old40")]
        cache = "（热缓存）" if data["已有缓存向量"] else "（冷建）"
        lines.append(f"| {data['模型']} | {values[0]:.5f} | {values[1]:.5f} | {values[2]:.5f} | {data['索引秒数']:.2f}{cache} | {data['子集']['internal']['查询平均秒数']:.4f} |")
    lines += ["\n小模型本轮首次冷建为190.24秒，见消融日志；向量对比复用了该索引，所以表中小模型列明确标为热缓存，不能和大模型冷建时间直接相除。\n",
              f"重排模型 `{benchmark['模型']}`，CPU 4线程，加载 {benchmark['加载秒数']:.3f} 秒。候选数和文本长度的逐次实测见 [重排耗时](../eval/results/iter3/rerank-benchmark.json)，最终实验采用 {benchmark['采用'][0]} 候选、每段最多 {benchmark['采用'][1]} 字符。\n",
              "| 冷／热重排配置（候选数，字符上限） | 三次秒数 |", "|---|---|"]
    for row in benchmark["测试"]:
        lines.append(f"| {row['候选数']}，{row['文本字符上限']} | {', '.join(f'{s:.3f}' for s in row['秒数'])} |")
    lines.append("\n三次速度测试使用首个调参问法，每次清空重排分数缓存；它是固定样本CPU测量，不是所有题型或p95延迟保证。4候选虽在该样本达标，但覆盖明显退步，因此冻结配置不启用重排。\n")
    lines += ["\n### 在线原口径与复核口径\n", "原口径使用原GLM提示；复核正确率分母仅为最终一致的回答数，同时报告争议数。两种分母不能混为总体正确率。\n",
              "| 子集 | 作答模型 | 原口径严格正确 | 复核一致部分严格正确 | 争议数 | 初次一致率 | 最终一致率 |", "|---|---|---:|---:|---:|---:|---:|"]
    for split_name, splits in (("调参100", ["tune","old40"]), ("内部验证60",["internal"]), ("报告80",["report80"])):
        for model in ("deepseek-flash","glm-5.3"):
            row=model_summary(model,splits)
            lines.append(f"| {split_name} | {model} | {format_scores(row)} | {row['争议数']} | {row['初次一致题数']/row['一致率分母']:.5f} | {row['复核一致题数']/row['一致率分母']:.5f} |")
    report = read(OUT/"stages/report-frozen.json")["子集"]["report80"]["总体"]
    lines += ["\n### 冻结后报告80题对比\n", "| 指标 | 第二轮冻结 | 第三轮冻结 |", "|---|---:|---:|",
              f"| 依据全中率 | 0.875 | {report['依据全中率']:.5f} |",
              f"| 必须写覆盖率 | 0.826 | {report['必须写覆盖率']:.5f} |"]
    for model, old in (("deepseek-flash",.9),("glm-5.3",.9375)):
        row=model_summary(model,["report80"])
        lines.append(f"| {model} 原口径严格正确率 | {old:.5f} | {row['原口径正确题数']/row['原口径分母']:.5f} |")
    lines += ["\n各阶段原始回答、双评审理由和争议列表保存在 `eval/results/iter3/online/`。内部验证及报告只向执行者显示汇总；未根据逐题失分继续修改。在线成绩不证明本地小模型达到0.90，也不证明独立验证集或实际部署达到要求。本轮未调用Ollama、未使用GPU、未运行禁用验证集。\n",
              "报告题仍有未全对的题型如下，仅列原口径通过数量，不输出具体错题：\n", "| 题型 | DeepSeek通过／题数 | GLM通过／题数 |", "|---|---:|---:|"]
    typed = {m: read(OUT/"online/frozen"/m/"report80/summary.json")["双评审"]["分题型"] for m in ("deepseek-flash","glm-5.3")}
    for kind in sorted(typed["deepseek-flash"]):
        ds, glm = (typed[m][kind] for m in ("deepseek-flash","glm-5.3"))
        if any(r["原口径正确题数"] < r["原口径分母"] for r in (ds,glm)):
            lines.append(f"| {TYPES.get(kind,kind)} | {ds['原口径正确题数']}/{ds['原口径分母']} | {glm['原口径正确题数']}/{glm['原口径分母']} |")
    path=ROOT/"docs/问答改进记录.md"
    text=path.read_text(encoding="utf-8").replace("实验进行中，未冻结，不以未完成的实验声称达到目标。", "已按本节停止条件冻结并完成报告评测；是否达标以以下实测数字为准。")
    text=text.replace("协议合成测试 17 项通过（独立 basetemp，退出 0），尚待本轮真实在线评测。", "协议合成测试17项通过（独立basetemp，退出0）；本轮真实在线评测见下表。")
    text=text.replace("GLM报告阶段正在运行；此处只记录已完成阶段，待完整结果后汇总。", "GLM报告阶段已完成，完整汇总见下文。")
    path.write_text(text+"\n".join(lines),encoding="utf-8")


if __name__ == "__main__":
    main()
