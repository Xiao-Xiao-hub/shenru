"""在本地隔离全部题集；索引只返回文件、编号和分数，不向老师展示题目。"""

import json
import re
import unicodedata
from collections import Counter

import numpy as np
import yaml

from shenru.embed import VectorIndex
from shenru.store import Store

from .common import PILOT, ROOT, parse, record, rows, save


def norm(text):
    return re.sub(r"[\W_]+", "", unicodedata.normalize("NFKC", text).casefold())


def corpus():
    for p in sorted((ROOT / "data/eval").rglob("*.jsonl")):
        for i, line in enumerate(p.read_text(encoding="utf-8-sig").splitlines(), 1):
            if not line.strip():
                continue
            r = json.loads(line)
            q = r.get("question") or " ".join(r["narrative"].values())
            yield (
                p.relative_to(ROOT).as_posix(),
                str(r.get("id") or r.get("candidate_id") or i),
                q,
            )


class Literal:
    def __init__(self, texts):
        self.exact = {}
        self.grams = {}
        for i, t in enumerate(texts):
            s = norm(t)
            if not s:
                raise ValueError("空题干")
            self.exact.setdefault(s, i)
            for j in range(len(s) - 12):
                self.grams.setdefault(s[j : j + 13], i)

    def match(self, t):
        s = norm(t)
        if s in self.exact:
            return "原题", self.exact[s]
        for j in range(len(s) - 12):
            if s[j : j + 13] in self.grams:
                return "13字重合", self.grams[s[j : j + 13]]
        return "", None


def intent_keys(text, gases):
    # 对同一物质的报警值询问，改单位或语序仍会泄露同一测试点。
    keys = set()
    if re.search(r"报警|报.{0,2}警|设定值|ppm|mg[/／]m|换算", text, re.IGNORECASE):
        keys.update(
            "气体报警值:" + g for g in re.findall("|".join(map(re.escape, gases)), text)
        )
    # 低相似度的同一判定点在抽查中出现。仅在本机查题库，生成器不读取这些规则。
    for name, patterns in (
        ("中断重入检测", ("中断|停工", "重[新进]|再.{0,3}进", "通风|检测")),
        ("监护阻止进入", ("监护", "防止|阻止", "进入")),
        ("发包资格审核记录", ("发包|外包|承包", "审核", "记录")),
        ("清淤持续通风", ("清淤|翻泥", "通风")),
        ("作业安全帽", ("头部防护|安全帽", "作业|进入|进人|下罐|通风")),
    ):
        if all(re.search(pattern, text) for pattern in patterns):
            keys.add(name)
    return keys


def vectors(model, texts):
    matrix = np.stack(list(model.embed(texts, batch_size=32)))
    return matrix / np.linalg.norm(matrix, axis=1, keepdims=True)


def main():
    a = parse(__doc__)
    entries = list(corpus())
    refs = [e[2] for e in entries]
    candidates = [r for r in rows("questions") if r["index"] < a.limit]
    inventory = Counter(e[0] for e in entries)
    print("本地隔离库", inventory, "待查候选", len(candidates))
    if a.dry_run:
        return
    exact = Literal(refs)
    model = VectorIndex(Store()).model
    refmat = vectors(model, refs)
    reasons = Counter()
    accepted = set()
    gases = sorted(
        yaml.safe_load((ROOT / "data/seed/obligations.gb46768.yaml").read_text())[
            "tables"
        ]["gas_alarm_mgm3"],
        key=len,
        reverse=True,
    )
    concepts = {k: i for i, t in enumerate(refs) for k in intent_keys(t, gases)}
    audit_path = PILOT / "audit_veto.json"
    veto = json.loads(audit_path.read_text()) if audit_path.exists() else {}
    for r in candidates:
        q = r["question"]
        sim = refmat @ vectors(model, [q])[0]
        near = int(sim.argmax())
        reason, match = exact.match(q)
        if not reason and sim[near] > 0.9:
            reason, match = "语义重合", near
        if not reason:
            same = sorted(intent_keys(q, gases) & concepts.keys())
            if same:
                reason, match = (
                    (
                        "同物质报警值"
                        if same[0].startswith("气体报警值:")
                        else "抽查归纳的同一考点"
                    ),
                    concepts[same[0]],
                )
            elif norm(q) in veto:
                reason = "人工判为近题"
        if not reason and norm(q) in accepted:
            reason = "候选重复"
        if not reason:
            accepted.add(norm(q))
        reasons[reason or "通过"] += 1
        record(
            "dedup",
            r
            | {
                "reason": reason,
                "nearest": entries[near][:2],
                "cosine": float(sim[near]),
                "literal_ref": entries[match][:2] if match is not None else None,
            },
        )
    save(
        PILOT / "dedup.json",
        {
            "files": inventory,
            "total": len(refs),
            "unique": len(set(map(norm, refs))),
            "model": "BAAI/bge-small-zh-v1.5",
            "threshold": 0.9,
            "results": reasons,
        },
    )


if __name__ == "__main__":
    main()
