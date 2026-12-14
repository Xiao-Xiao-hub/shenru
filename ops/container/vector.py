"""对题库前二十个题面执行纯向量检索，保留前十名节点与原始得分。"""
import json
from itertools import islice
from pathlib import Path

from shenru.embed import VectorIndex
from shenru.store import Store

if __name__ == "__main__":
    store = Store("/state/shenru.db")
    try:
        index = VectorIndex(store)
        with Path("data/eval/e5_qa_dev2.jsonl").open(encoding="utf-8") as questions:
            for line in islice(questions, 20):
                item = json.loads(line)
                scores = index.similarities(item["question"])
                hits = sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))[:10]
                assert len(hits) == 10
                print(json.dumps({"id": item["id"], "题面": item["question"], "前十名": hits}, ensure_ascii=False))
    finally:
        store.close()
