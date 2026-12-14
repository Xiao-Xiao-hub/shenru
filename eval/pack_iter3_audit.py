"""只根据三组汇总形成规则贡献表；不读取逐题结果。"""
import json
from eval.pack_iter3 import OUT, ROOT, write
from shenru.pack import RULES

LABELS = dict(zip(RULES, ("口语别名", "方面识别", "小节并列补齐", "案例主路径", "罚则父款回溯", "时间补充",
                        "长度退让", "父子列项补全", "定义问法筛选", "表格映射", "点名文件聚焦", "同方面必须写判定")))


def main():
    base = json.loads((OUT/"ablation/baseline.json").read_text(encoding="utf-8"))
    rows, disabled = [], []
    for rule in RULES:
        source = OUT/"ablation"/f"without_{rule}.json"
        if rule == "aliases" and (OUT/"ablation/without_aliases_complete.json").exists():
            source = OUT/"ablation/without_aliases_complete.json"
        data = json.loads(source.read_text(encoding="utf-8"))
        contribution = {split: {metric: base["子集"][split]["总体"][metric]-data["子集"][split]["总体"][metric]
            for metric in ("依据全中率", "必须写覆盖率")} for split in ("tune", "internal", "old40")}
        tuning_gain = any(v > 1e-9 for split in ("tune", "old40") for v in contribution[split].values())
        no_validation_gain = all(v <= 1e-9 for v in contribution["internal"].values())
        if tuning_gain and no_validation_gain:
            disabled.append(rule)
        rows.append({"规则": rule, "名称": LABELS[rule], "贡献": contribution, "默认关闭": rule in disabled,
                     "来源": str(source.relative_to(OUT))})
    result = {"说明": "贡献=全开基线减关闭本类；正数表示该类对指标有贡献，零不代表原文内容完整。", "规则": rows, "关闭规则": disabled}
    write(OUT/"rule-audit.json", result)
    write(OUT/"policy-config.json", {"关闭规则": disabled, "重排": False})
    lines = ["\n\n### 规则消融（第三轮）\n", "调参100题分为新调参60题与开发旧40题分别报告。每格为“依据全中率贡献 / 必须写覆盖贡献”，贡献为全开减关闭，正数表示有用。\n",
             "| 规则 | 新调参60 | 内部验证60 | 开发旧40 | 决策 |", "|---|---:|---:|---:|---|"]
    for row in rows:
        cells = [" / ".join(f"{v:+.5f}" for v in row["贡献"][split].values()) for split in ("tune", "internal", "old40")]
        lines.append("| "+" | ".join([row["名称"], *cells, "默认关闭" if row["默认关闭"] else "保留"])+" |")
    lines.append("\n仅调参侧有贡献而内部验证无贡献或有害的规则默认关闭，仍保留显式实验开关及历史行为测试。父子补全的条级锚点计数不敏感，不能据零贡献删除原文列项；长度退让保障返回容量，也不按覆盖率零贡献删除。逐类汇总见 [消融目录](../eval/results/iter3/ablation/)。\n")
    path = ROOT/"docs/问答改进记录.md"
    text = path.read_text(encoding="utf-8")
    marker = "### 规则消融（第三轮）"
    if marker in text:
        start = text.index(marker)
        end = text.find("\n### ", start+len(marker))
        text = text[:start].rstrip()+"\n".join(lines)+(text[end:] if end >= 0 else "")
    else:
        text += "\n".join(lines)
    path.write_text(text, encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
