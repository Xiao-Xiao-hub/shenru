"""冻结发布集并按固定种子抽六十行，重新核对来源、问题、笔记、首句及拒答边界。"""

import argparse
import json
import random
from concurrent.futures import ThreadPoolExecutor

from .common import dump, save, sha
from .convert import lines
from .raft import REFUSAL
from .v2_grade import OUT, D, ask, read

PROMPT = """你是独立抽查员，只看本次原始观察和成品。逐条审查以下六方面。返回 JSON，字段 independent, authentic, aligned, supported, clean, contrast 均为布尔，另给 reason 具体短理由。问题能否独立定位所问，回执中的依据是否对应本案且为真实资料，笔记和正文第一句是否与原文同向，是否添加证据之外的实质事实、法定项目或将候选材料当定论，缺据拒答是否纯净，若为有据对照所问事实是否确实在呈现给模型的观察中。尤其检查罚则与被违反项、谁有义务、原文含本数的限定、个案推断和当事人。规划行单独评价检索点是否暗加所问答案，规划行没有笔记安排是符合要求的。若非拒答或非对照则对应项为 true。各结论相互独立。"""


def main(round_number):
    population = list(
        map(json.loads, (OUT / "provenance.jsonl").read_text().splitlines())
    )
    snapshot = OUT / f"audit-{round_number}.population.json"
    if snapshot.exists():
        if read(snapshot)["有序行哈希"] != sha(
            dump([r["swift_sha256"] for r in population])
        ):
            raise ValueError("该轮抽样总体已冻结，重筛请使用新的轮次")
        if (OUT / f"audit-{round_number}.jsonl").exists():
            return
    sample = random.Random(26112400 + round_number).sample(population, 60)

    def examine(x):
        r = read(D / "trace" / (x["id"] + ".json"))
        a = read(D / "grade" / (x["id"] + ".json"))["attempts"][-1]
        raw = all(sha(dump(c["result"])) == c["sha256"] for c in r["raw"] + r["noise"])
        obs = [c["result"] for c in r["views"]]
        shown = x["part"] == "作答"
        reply = a["answer"] if shown else r["plan"]
        data = {
            "题目": r["question"],
            "类别": x["category"],
            "本行": x["part"],
            "观察": obs,
            "笔记": a["note"] if shown else "",
            "答案": reply,
        }
        verdict = ask("v2随机抽查", r["id"] + "/" + x["part"], PROMPT, data, 650)
        refusal = not r["missing"] or not shown or reply == REFUSAL
        ok = (
            raw
            and refusal
            and all(
                verdict.get(k) is True
                for k in (
                    "independent",
                    "authentic",
                    "aligned",
                    "supported",
                    "clean",
                    "contrast",
                )
            )
        )
        return {
            "id": x["id"],
            "split": x["split"],
            "line": x["line"],
            "part": x["part"],
            "category": x["category"],
            "sha256": x["swift_sha256"],
            "raw_hash_ok": raw,
            "refusal_ok": refusal,
            "review": verdict,
            "passed": ok,
        }

    with ThreadPoolExecutor(max_workers=12) as ex:
        audited = list(ex.map(examine, sample))
    lines(OUT / f"audit-{round_number}.jsonl", audited)
    save(
        OUT / f"audit-{round_number}.population.json",
        {
            "种子": 26112400 + round_number,
            "总体": len(population),
            "有序行哈希": sha(dump([r["swift_sha256"] for r in population])),
        },
    )
    print(len(audited), sum(x["passed"] for x in audited))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--round", type=int, default=1)
    main(ap.parse_args().round)
