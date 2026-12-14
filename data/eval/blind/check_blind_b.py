"""在本目录运行 python3 -I check.py。逐项复核盲测集、原题记录与本地法规。"""
import json
import re
from collections import Counter
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
SOURCES = ROOT.parent / "sources"
DEFAULT_DATE = "2026-11-17"
JUDGMENT = "（判断对错并说明依据）"


def load_laws():
    catalogue, clauses = {}, {}
    for line in (SOURCES / "00-文件清单.md").read_text(encoding="utf-8").splitlines():
        fields = [s.strip() for s in line.strip("|").split("|")]
        if len(fields) != 8 or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", fields[4]):
            continue
        code, name, _, _, start, end, *_ = fields
        catalogue[code] = (name, start, end)
        document = (SOURCES / (code + ".md")).read_text(encoding="utf-8")
        pattern = r"^【([^】]+)】（([^；\n]+)；生效 (\d{4}-\d{2}-\d{2})(?:，失效 (\d{4}-\d{2}-\d{2}))?）[^\n]*\n(.*?)(?=^【|\Z)"
        for match in re.finditer(pattern, document, re.M | re.S):
            anchor, position, since, until, body = match.groups()
            if anchor.split("#")[0] != code or anchor in clauses:
                raise ValueError(f"材料依据编号冲突：{anchor}")
            clauses[anchor] = (code, position, since, until, body.strip())
    if len(catalogue) != 13:
        raise ValueError("未能读取清单中的全部十三份文件")
    return catalogue, clauses


def rows(name):
    return [json.loads(s) for s in (ROOT / name).read_text(encoding="utf-8").splitlines()]


def inside(day, start, end):
    return start <= day and (not end or day < end)


def page_text(text):
    # 中公建设工程网在跨页处插入页眉，下列文字属于版面元素。
    return re.sub(r"\s+", "", text.replace("做题宝 www.zkexam.com", ""))


def verify():
    catalogue, clauses = load_laws()
    candidates, blind = rows("candidates.jsonl"), rows("blind_b.jsonl")
    checks, errors = Counter(), []
    def check(name, passed, item):
        checks[name] += 1
        if not passed:
            errors.append(f"{item}　{name}")
    kept = {}
    snapshots = {}
    raw_dir = (ROOT / "raw").resolve()
    seen_stems, usage, publishers = set(), Counter(), Counter()
    for i, c in enumerate(candidates, 1):
        cid = c["candidate_id"]
        check("候选记录及结论", cid == f"C{i:03d}" and c["reason"] and c["conclusion"] in
              {"保留","超出收录范围","原题答案存疑","重复"} and c["official_answer"] and c["question"], cid)
        snapshot = (ROOT / c["raw_file"]).resolve()
        if snapshot.parent != raw_dir:
            raise ValueError(f"{cid} 的来源快照路径无效")
        if snapshot not in snapshots:
            snapshots[snapshot] = page_text(snapshot.read_text(encoding="utf-8"))
        original = snapshots[snapshot]
        check("题干及各选项可回溯到网页或文档快照",
              all(page_text(part) in original for part in (c["question"], *c["options"])), cid)
        if c["form"] == "简答":
            check("来源答复逐字可回溯", page_text(c["official_answer"]) in original, cid)
        if c["conclusion"] == "保留":
            check("候选与入选题一一对应", c["blind_id"] not in kept, cid)
            kept[c["blind_id"]] = c
    check("候选数不少于一百", len(candidates) >= 100, "全卷")
    check("入选规模及关联", len(kept) == len(blind) and len(blind) >= 30, "全卷")
    fieldset = set("id type question date industry difficulty answer key_points must_not anchors quotes source".split())
    for i, r in enumerate(blind, 1):
        wid = f"W{i:03d}"
        check("编号连续且字段齐全", r.keys() >= fieldset and r["id"] == wid, wid)
        c, s = kept[wid], r["source"]
        for name in ("title","url","publisher","published","official_answer"):
            check("来源字段及原答案一致", name in s and s[name] == c[name], wid)
        check("来源网址", urlsplit(s["url"]).scheme in ("https","http") and urlsplit(s["url"]).hostname, wid)
        usage[s["url"]] += 1
        publishers[s["publisher"]] += 1
        prompt = "\n".join([c["question"], *c["options"]]) + (JUDGMENT if c["form"] == "判断" else "")
        check("原题及全部选项一致", r["question"] == prompt, wid)
        check("无相同题干及选项组合", prompt not in seen_stems, wid)
        seen_stems.add(prompt)
        check("枚举值合法", r["type"] in {"requirement","threshold","temporal","penalty","scope","multi_hop"}
              and r["difficulty"] in {"easy","medium","hard"} and r["industry"] in
              {None,"冶金","有色","建材","机械","轻工","纺织","烟草","商贸","工贸"}, wid)
        for key, low, high in [("key_points",1,4),("must_not",1,2),("anchors",1,3),("quotes",1,3)]:
            v=r[key]
            check("列表数量和非空文本", isinstance(v,list) and low<=len(v)<=high and
                  all(isinstance(x,str) and x.strip() for x in v), wid)
        check("依据引句逐一配对", len(r["anchors"])==len(r["quotes"]) and
              len(set(r["anchors"]))==len(r["anchors"]) and r["answer"].strip(), wid)
        check("候选核对记录与盲测依据一致",
              (c["anchors"], c["quotes"]) == (r["anchors"], r["quotes"]), wid)
        day=r["date"]
        check("作答日期格式及取值", date.fromisoformat(day).isoformat()==day and
              day in (DEFAULT_DATE, s["published"]), wid)
        for a,q in zip(r["anchors"],r["quotes"]):
            check("依据编号存在", a in clauses, wid+" "+a)
            if a not in clauses: continue
            code, _, since, until, body = clauses[a]
            _, start, end = catalogue[code]
            check("引句为对应条款的连续原文", q in body, wid+" "+a)
            check("文件与条款在作答日同时有效", inside(day,start,end) and inside(day,since,until), wid+" "+a)
    check("入选来源不少于六个", len(usage)>=6, "全卷")
    check("单一来源取用上限", all(n<=12 for n in usage.values()) and all(n<=12 for n in publishers.values()), "全卷")
    for c in candidates:
        if c["conclusion"]=="重复":
            check("重复题有入选对照", c.get("duplicate_of") in kept, c["candidate_id"])
    report = [f"自检{'未通过' if errors else '通过'}",f"材料 {len(catalogue)} 份，候选 {len(candidates)} 道，入选 {len(blind)} 道，入选来源 {len(usage)} 个。",
              *[f"{k}：核验 {n} 项" for k,n in checks.items()],
              f"单页最多 {max(usage.values(),default=0)} 道，同一署名发布单位最多 {max(publishers.values(),default=0)} 道。",
              "有效期含生效日，不含失效日。日期同时对照清单和条款标头。",
              f"错误 {len(errors)} 项", *errors]
    return report, bool(errors)


if __name__ == "__main__":
    try:
        report, failed = verify()
    except (OSError, ValueError, TypeError, KeyError) as exc:
        report, failed = ["自检未通过",f"文件或字段读取失败：{exc}"], True
    result = "\n".join(report)+"\n"
    (ROOT/"check-result.txt").write_text(result,encoding="utf-8")
    print(result,end="")
    raise SystemExit(int(failed))
