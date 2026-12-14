"""逐题核实临界点的题设、原文和首句，不把只问罚款范围的题计入临界题。"""

import re
from concurrent.futures import ThreadPoolExecutor

from .common import save
from .v2_grade import D, ask, read


def quantities(text):
    digits = "零一二三四五六七八九"

    def number(m):
        s = m[0]
        if all(c in digits for c in s):
            return "".join(str(digits.index(c)) for c in s)
        total = n = 0
        for c in s:
            if c in digits:
                n = digits.index(c)
            else:
                total += (n or 1) * {"十": 10, "百": 100, "千": 1000}[c]
                n = 0
        return str(total + n)

    text = re.sub(
        r"[零一二三四五六七八九十百千]+",
        number,
        text.replace("两", "二").replace(" ", "").replace("米", "m").lower(),
    )
    return set(
        re.findall(
            r"\d+(?:\.\d+)?(?:个工作日|工作日|万元|个月|学时|小时|分钟|年|月|日|天|名|人|个|元|倍|%|m)|百分之\d+",
            text,
        )
    )


def check(p):
    out = D / "边界核实" / p.name
    if not read(p)["passed"]:
        return
    r = read(D / "trace" / p.name)
    a = read(p)["attempts"][-1]
    verdict = (
        read(out)["verdict"]
        if out.exists()
        else ask(
            "v2临界复核",
            r["id"],
            """你是独立的边界审核员。返回 JSON，题中数值=题目中的连续原话（必须包含具体数值及单位），原文门槛=原文中连续引句（含相同数值或等值写法），相等=布尔，范围清楚=布尔，理由=一句话。只在题设给出实际或明确假设的数值且恰等于这项规制的门槛，而非只复述条号、询问起点、把拘留日数误当行为持续时间，才通过相等。若问题明问适用范围、一般义务而非相等点的后果也判否。审核笔记和首句有无和原文、正文矛盾；包括声称‘含本数’又说原文没界定。仅在相等点的答复照实引用比较词，原文未交代则明确说明未界定而没有擅作规定时通过范围清楚。周期类明确每三年允许直接解释三年期满。拒绝将没有数字的义务认成一人下限。""",
            {
                "问题": r["question"],
                "笔记": a["note"],
                "正文": a["answer"],
                "原文": r["views"][-1]["result"]["原文"],
            },
            430,
        )
    )
    common = sorted(
        quantities(r["question"]) & quantities(r["views"][-1]["result"]["原文"])
    )
    passed = bool(
        common and verdict.get("相等") is True and verdict.get("范围清楚") is True
    )
    save(out, {"id": r["id"], "passed": passed, "共同数值": common, "verdict": verdict})


if __name__ == "__main__":
    with ThreadPoolExecutor(max_workers=24) as ex:
        list(ex.map(check, (D / "grade").glob("N2-*.json")))
