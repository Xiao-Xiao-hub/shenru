"""经 DataMate 接口登记模型、上传三份法规并开始国标和部令的 GRAPH 建库。"""
import argparse
import hashlib
import json
from pathlib import Path
import time
import uuid

import httpx

DOCS = ["gb46768-2025", "order13-2023", "db11t852-2019"]


def data(response):
    response.raise_for_status()
    body = response.json()
    if str(body.get("code")) != "0":
        raise RuntimeError(f"接口失败 {response.request.url.path}，{body.get('message')}")
    return body["data"]


def main(args):
    if args.state.exists():
        raise FileExistsError("状态文件已存在，可用 freeze_graph.py 继续现有实验")
    client = httpx.Client(base_url=args.server.rstrip("/") + "/api/", timeout=120)
    ids = {}
    for kind, model, url in [("CHAT", args.chat, args.chat_url),
                             ("EMBEDDING", args.embedding, args.embedding_url)]:
        response = client.post("models/create", json={"modelName": model, "provider": "OpenAI",
            "type": kind, "baseUrl": url, "apiKey": "local", "isEnabled": True})
        ids[kind] = data(response)["id"]
    name = "Shenru_" + uuid.uuid4().hex[:10]
    dataset = data(client.post("data-management/datasets", json={"name": name, "datasetType": "TEXT"}))["id"]
    path = f"data-management/datasets/{dataset}/files"
    for slug in DOCS:
        content = (args.raw / slug / "text.md").read_bytes()
        # 统一以 UTF-8 文本入库，保留转写件的页标和表格行。
        file_name = slug + ".txt"
        req = data(client.post(path + "/upload/pre-upload",
                   json={"hasArchive": False, "totalFileNum": 1, "totalSize": len(content)}))
        response = client.post(path + "/upload/chunk", files={"file": (file_name, content)},
            data={"reqId": req, "fileNo": 1, "chunkNo": 1, "totalChunkNum": 1, "fileName": file_name,
                  "checkSumHex": hashlib.sha256(content).hexdigest()})
        response.raise_for_status()
    for _ in range(40):
        files = data(client.get(path))["content"]
        if len(files) == len(DOCS):
            break
        time.sleep(1)
    by_name = {f["fileName"]: {"id": f["id"], "fileName": f["fileName"]} for f in files}
    files = [by_name[slug + ".txt"] for slug in DOCS]
    kb = data(client.post("knowledge-base/create", json={"name": name, "type": "GRAPH",
                          "embeddingModel": ids["EMBEDDING"], "chatModel": ids["CHAT"]}))
    state = {"name": name, "kb": kb, "dataset": dataset, "files": files, "models": ids}
    args.state.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    added = data(client.post(f"knowledge-base/{kb}/files", json={"chunkSize": 2000, "overlapSize": 0,
                                                                 "files": files[:2]}))
    print("已提交国标与部令", added)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("raw", type=Path)
    p.add_argument("state", type=Path)
    p.add_argument("--server", default="http://127.0.0.1:8080")
    p.add_argument("--chat-url", default="http://host.docker.internal:18741/v1")
    p.add_argument("--embedding-url", default="http://host.docker.internal:18741/v1")
    p.add_argument("--chat", default="deepseek-flash")
    p.add_argument("--embedding", default="BAAI/bge-small-zh-v1.5")
    main(p.parse_args())
