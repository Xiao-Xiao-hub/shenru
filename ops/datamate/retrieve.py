"""按 Nexent 的 HTTP 协议检索三份法规，只向服务传入前十个题面。"""
import argparse
import json
from itertools import islice
from pathlib import Path
from time import perf_counter
import httpx
from prepare_kb import data


def probe(server, kb_name, questions):
    client = httpx.Client(base_url=server.rstrip("/") + "/api/", timeout=120)
    page = 1
    while True:
        listing = data(client.post("knowledge-base/list", json={"page": page, "size": 20}))
        ids = [v["id"] for v in listing["content"] if v["name"] == kb_name]
        if ids:
            break
        if page >= listing["totalPages"]:
            raise ValueError("找不到指定知识库")
        page += 1
    files = data(client.get(f"knowledge-base/{ids[0]}/files"))["content"]
    if len(files) != 3 or any(f["status"] != "PROCESSED" for f in files):
        raise ValueError("三份法规尚未全部处理成功")
    rows = []
    with questions.open(encoding="utf-8") as stream:
        for line in islice(stream, 10):
            payload = {"query": json.loads(line)["question"], "topK": 3, "threshold": 0.2,
                       "knowledgeBaseIds": ids}
            start = perf_counter()
            response = client.post("knowledge-base/retrieve", json=payload)
            results = data(response)
            rows.append({"请求": payload, "HTTP": response.status_code, "耗时秒": round(perf_counter()-start, 3),
                         "结果条数": len(results), "响应": response.json()})
    return {"知识库": kb_name, "文件": [{"名称": f["fileName"], "状态": f["status"]} for f in files],
            "查询": rows}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("kb_name")
    p.add_argument("output", type=Path)
    p.add_argument("--server", default="http://localhost:8080")
    p.add_argument("--questions", type=Path, default=Path("data/eval/e5_qa_dev2.jsonl"))
    args = p.parse_args()
    result = probe(args.server, args.kb_name, args.questions)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
