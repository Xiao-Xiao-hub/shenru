"""实验期间给本机容器提供离线向量接口，可选转发指定的开发期聊天模型。"""
import base64
import json

import jsonschema
import os
from pathlib import Path

import httpx
from fastembed import TextEmbedding
from starlette.applications import Starlette
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.concurrency import run_in_threadpool

MODEL = "BAAI/bge-small-zh-v1.5"


async def embeddings(request):
    body = await request.json()
    if body.get("model") != MODEL:
        return Response(status_code=400)
    texts = body["input"]
    if isinstance(texts, str):
        texts = [texts]
    if texts and isinstance(texts[0], int):
        texts = [texts]
    if texts and isinstance(texts[0], list):
        import tiktoken
        texts = tiktoken.get_encoding("cl100k_base").decode_batch(texts)
    vectors = await run_in_threadpool(lambda: list(encoder.embed(texts)))
    items = []
    for i, vector in enumerate(vectors):
        value = (base64.b64encode(vector.astype("<f4").tobytes()).decode("ascii")
                 if body.get("encoding_format") == "base64" else vector.tolist())
        items.append({"object": "embedding", "index": i, "embedding": value})
    return JSONResponse({"object": "list", "model": MODEL, "data": items})


async def chat(request):
    body = await request.json()
    if body.get("model") != "deepseek-flash" or body.get("stream"):
        return Response(status_code=400)
    body["thinking"] = {"type": "disabled"}
    schema = None
    requested = body.get("response_format", {})
    if requested.get("type") == "json_schema":
        schema = requested["json_schema"]["schema"]
        body["response_format"] = {"type": "json_object"}
        body["messages"] = [{"role": "system", "content": "请返回符合此 JSON Schema 的 JSON 对象。"
                             + json.dumps(schema, ensure_ascii=False)}, *body["messages"]]
    async with httpx.AsyncClient(timeout=180) as client:
        res = await client.post("https://api.deepseek.com/v1/chat/completions", json=body,
                                headers={"Authorization": "Bearer " + os.environ["DEEPSEEK_API_KEY"]})
    if res.is_success and schema is not None:
        try:
            content = res.json()["choices"][0]["message"]["content"]
            jsonschema.validate(json.loads(content), schema)
        except (KeyError, IndexError, ValueError, jsonschema.ValidationError):
            return JSONResponse({"error": "关键词响应未通过原始结构校验"}, status_code=502)
    return Response(res.content, status_code=res.status_code, media_type="application/json")


if __name__ == "__main__":
    import argparse
    import uvicorn
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--development-chat", action="store_true")
    args = parser.parse_args()
    encoder = TextEmbedding(MODEL, cache_dir=str(Path.home()/".cache/shenru-embed"),
                            local_files_only=True, threads=2)
    routes = [Route("/v1/embeddings", embeddings, methods=["POST"])]
    if args.development_chat:
        if not os.environ.get("DEEPSEEK_API_KEY"):
            raise SystemExit("缺少开发期模型凭据")
        routes.append(Route("/v1/chat/completions", chat, methods=["POST"]))
    uvicorn.run(Starlette(routes=routes), host="127.0.0.1", port=18741, access_log=False)
