"""慎入单机版。在查看端的同一进程内提供对话和材料上传。"""
from __future__ import annotations

import argparse
import json
import logging
import os
from pathlib import Path, PureWindowsPath
from uuid import uuid4

import httpx
import uvicorn
from mcp.server.fastmcp.exceptions import ToolError
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException
from starlette.responses import RedirectResponse, StreamingResponse
from starlette.routing import Route

from .api import Service
from .llm.agent import BASE, MODEL, LocalTools, chat
from .store import Store
from .web import app as viewer

SUFFIXES = {".docx", ".xlsx", ".jpg", ".jpeg", ".png", ".pdf"}


async def save_files(form, directory: Path) -> None:
    uploads = form.getlist("files")
    if not uploads:
        raise HTTPException(400, "请至少选择一份作业材料。")
    names = set()
    for file in uploads:
        name = file.filename if isinstance(file, UploadFile) else ""
        if (not name or PureWindowsPath(name).name != name or ":" in name or PureWindowsPath(name).is_reserved()
                or Path(name).suffix.lower() not in SUFFIXES):
            raise HTTPException(400, "请上传文件名有效的 DOCX、XLSX、JPG、PNG 或 PDF 材料。")
        if name.casefold() in names:
            raise HTTPException(400, "有同名文件，请改名后重新选择。")
        names.add(name.casefold())
    directory.mkdir()
    for file in uploads:
        with (directory / file.filename).open("xb") as target:
            while block := await file.read(1024 * 1024):
                target.write(block)


def create_app(service: Service, *, base=BASE, model=MODEL, transport=None):
    materials = Path(service.materials_root or "data/jobs")
    materials.mkdir(parents=True, exist_ok=True)
    service.materials_root = str(materials.resolve())
    tools = LocalTools(service)
    app = viewer.create_app(service, standalone=True)

    async def check(request):
        job = "J-" + uuid4().hex[:12]
        try:
            async with request.form() as form:
                await save_files(form, materials / job)
                title = str(form.get("title", "")).strip() or f"上传作业 {job}"
            result = await tools.call("job_ingest_files", dict(job_id=job, title=title, folder=job))
            if "错误" not in result:
                result = await tools.call("job_check", dict(job_id=job))
            if "错误" in result:
                raise HTTPException(400, result["错误"])
        except (OSError, ToolError) as exc:
            raise HTTPException(400, "材料保存或核查失败，请检查文件是否可读及材料目录是否可写。") from exc
        return RedirectResponse(viewer.url("job", job), status_code=303)

    async def ask(request):
        try:
            body = await request.json()
        except ValueError:
            raise HTTPException(400, "对话请求格式错误。")
        if not isinstance(body, dict) or not isinstance(body.get("history", []), list):
            raise HTTPException(400, "对话请求格式错误。")
        question = body.get("question")
        if not isinstance(question, str) or not question.strip():
            raise HTTPException(400, "请先填写问题。")

        def sse(event):
            return "data: " + json.dumps(event, ensure_ascii=False) + "\n\n"

        async def events():
            try:
                async for event in chat(tools, question.strip(), body.get("history", []),
                                        base=base, model=model, transport=transport):
                    yield sse(event)
                return
            except httpx.HTTPStatusError as exc:
                message = f"Ollama 返回 HTTP {exc.response.status_code}，请检查模型 {model} 是否已安装并可用。"
            except httpx.RequestError:
                message = "无法连接 Ollama 或等待回答超时，请检查服务是否已启动、地址和端口是否正确。"
            except ToolError:
                message = "工具调用失败，请核对输入材料、编号或问题后重试。"
            except (ValueError, KeyError, TypeError):
                message = "模型返回的内容不完整或格式异常，请简化问题后重试。"
            except Exception:
                logging.exception("生成回答失败")
                message = "生成回答失败，请检查本机服务日志。"
            yield sse({"type": "error", "text": message})

        return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})

    app.routes.extend([Route("/chat", ask, methods=["POST"]), Route("/check", check, methods=["POST"])])
    return app


def main():
    parser = argparse.ArgumentParser(description="慎入 · 本机问答和作业核查")
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--port", type=int, default=8910)
    parser.add_argument("--llm-base", default=BASE)
    parser.add_argument("--model", default=MODEL)
    parser.add_argument("--materials", default="data/jobs")
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error("数据库不存在，请先用 python -m shenru.build 构建。")
    os.environ.setdefault("SHENRU_EMBED_OFFLINE", "1")
    from .embed import open_index
    store = Store(args.db, backend="sqlite")
    try:
        service = Service(store, materials_root=args.materials)
        service.vectors = open_index(store)
        print("检索方式：" + ("关键词 + 向量融合" if service.vectors else "关键词"), flush=True)
        uvicorn.run(create_app(service, base=args.llm_base, model=args.model), host="127.0.0.1", port=args.port)
    finally:
        store.close()


if __name__ == "__main__":
    main()
