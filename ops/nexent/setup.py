"""通过 Nexent v2.8.5 的公开接口幂等配置慎入，按对话后端登记模型。"""
from __future__ import annotations

import argparse
import hashlib
import mimetypes
import json
import os
import re
import secrets
import sys
import subprocess
import sqlite3
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from shenru.llm.backend import chat_options, resolve_backend

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_ENV = ROOT / "secrets/nexent.env"   # 仓库内 secrets/ 已在 .gitignore 中忽略；其他位置用 --env-file 指定
# 智能体默认绑定的工具（SHENRU_AGENT_TOOLS 可改；填 all 绑定全部工具加平台知识库检索）
AGENT_TOOLS = ["regulation_lookup", "cite", "kg_search", "job_check", "job_ingest_files", "explain",
               "violation_determine", "feedback_submit", "update_apply"]


def load_env(path: Path) -> dict[str, str]:
    """环境变量优先；不执行 dotenv 中的任何内容。"""
    values: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip('"').strip("'")
    return values | dict(os.environ)


def save_missing(path: Path, values: dict[str, str], additions: dict[str, str]) -> None:
    """凭据只追加到用户指定的仓库外文件。"""
    missing = {k: v for k, v in additions.items() if k not in values}
    if missing:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as stream:
            stream.write("\n# 慎入 Nexent 集成\n")
            for key, value in missing.items():
                stream.write(f"{key}={value}\n")
        values.update(missing)


def write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        stream.write(json.dumps(value, ensure_ascii=False, indent=2))
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def prompt_sections(path: Path) -> dict[str, str]:
    """保留唯一来源的三段正文，不调用平台提示词生成器。"""
    content = path.read_text(encoding="utf-8")
    result = {}
    for name, heading in [("duty", "职责（duty）"), ("constraint", "约束（constraint）"),
                          ("few_shot", "示例（few-shot）")]:
        match = re.search(r"^## " + re.escape(heading) + r"\n(.*?)(?=^## |\Z)", content, re.M | re.S)
        if not match:
            raise ValueError(f"提示词缺少段落：{heading}")
        result[name] = match.group(1).strip()
    return result


def environment_record(env: dict[str, str]) -> dict[str, Any]:
    """仅记录复现所需的非敏感配置。"""
    if (ROOT / ".git").exists():
        commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    else:
        commit = os.environ.get("SHENRU_SOURCE_REVISION") or None
    current = Path(env.get("SHENRU_CURRENT_FILE", str(ROOT / "run/current.txt")))
    db = current.read_text(encoding="utf-8-sig").strip() if current.exists() else None
    version = None
    if db and Path(db).exists():
        with sqlite3.connect(Path(db).as_uri() + "?mode=ro", uri=True) as connection:
            version = connection.execute("SELECT MAX(version) FROM kg_versions").fetchone()[0]
    return {"code_commit": commit, "db_path": db, "database_version": version,
            "model": (env.get("SHENRU_NEXENT_MODEL") if env.get("SHENRU_LLM_BACKEND", "ollama") == "ollama"
                      else env.get("SHENRU_LLM_MODEL")), "num_ctx": env.get("SHENRU_NUM_CTX"),
            "prompt_sha256": hashlib.sha256((ROOT / "nexent/prompts/shenru-main.md").read_bytes()).hexdigest()}


def agent_revision(record: dict[str, Any]) -> dict[str, Any]:
    """比较真正影响运行的配置，忽略版本号、时间和实例 ID。"""
    result = {k: record.get(k) for k in ("name", "display_name", "description", "prompt", "model_ids",
        "max_steps", "requested_output_tokens", "context_policy", "model_params_override")}
    result["tools"] = {x["name"]: {p["name"]: p.get("default") for p in x.get("params", [])}
                       for x in record.get("tools", []) if x.get("enabled")}
    result["skills"] = {str(x["skill_id"]): x.get("config_values") or {}
                        for x in record.get("skills", []) if x.get("enabled")}
    return result


class Nexent:
    def __init__(self, env_file: Path = DEFAULT_ENV):
        self.env_file = env_file
        self.env = load_env(env_file)
        self.backend = resolve_backend(self.env.get("SHENRU_LLM_BACKEND"))
        self.llm_display = "慎入本地对话" if self.backend == "ollama" else f"慎入 {self.backend} 对话"
        save_missing(env_file, self.env, {
            "SHENRU_NEXENT_WEB_URL": "http://localhost:3001",
            "SHENRU_NEXENT_CONFIG_URL": "http://localhost:5010",
            "SHENRU_NEXENT_RUNTIME_URL": "http://localhost:5014",
            "SHENRU_OLLAMA_URL": "http://127.0.0.1:11434",
            "SHENRU_LLM_BASE_URL": "http://host.docker.internal:11434/v1",
            "SHENRU_LLM_MODEL": "qwen3.5:9b",
            "SHENRU_EMBEDDING_MODEL": "qwen3-embedding:0.6b",
            "SHENRU_LLM_API_KEY": "ollama",
            "SHENRU_MCP_ASSETS_URL": "http://host.docker.internal:8901/sse",
            "SHENRU_MCP_KG_URL": "http://host.docker.internal:8902/sse",
            "SHENRU_MCP_DECISION_URL": "http://host.docker.internal:8903/sse",
            "SHENRU_TENANT_NAME": "慎入",
            "SHENRU_ADMIN_EMAIL": "shenru-admin@example.com",
            "SHENRU_ADMIN_PASSWORD": secrets.token_urlsafe(28),
            "SHENRU_RAW_DIR": str(ROOT / "data/raw"),
            "SHENRU_NUM_CTX": "24576",
            "SHENRU_OUTPUT_TOKENS": "4096",
            **({"SHENRU_REASONING_EFFORT": "low"} if self.backend == "ollama" else {}),
        })
        self.client = httpx.Client(timeout=httpx.Timeout(900, connect=30), trust_env=False)
        self.base = self.env["SHENRU_NEXENT_CONFIG_URL"].rstrip("/")
        self.report: dict[str, Any] = {"started_at": datetime.now().astimezone().isoformat(), "steps": [],
                                     "environment": environment_record(self.env)}

    def log(self, message: str) -> None:
        print(message, flush=True)
        self.report["steps"].append({"time": datetime.now().astimezone().isoformat(), "message": message})

    def request(self, method: str, route: str, **kwargs: Any) -> Any:
        response = self.client.request(method, self.base + route, **kwargs)
        if response.is_error:
            # 不记录请求头、账号口令或服务器反射的完整请求体。
            try:
                detail = response.json().get("detail", "接口拒绝请求")
            except ValueError:
                detail = "非 JSON 响应"
            message = f"{method} {route}：HTTP {response.status_code}，{detail}"
            for key, value in self.env.items():
                if value and any(tag in key.upper() for tag in ("PASSWORD", "TOKEN", "SECRET", "API_KEY")):
                    message = message.replace(value, "[已隐藏]")
            raise RuntimeError(message)
        if not response.content:
            return None
        return response.json()

    def login(self, admin: bool = False) -> dict[str, Any]:
        prefix = "NEXENT_SUPER_ADMIN" if admin else "SHENRU_ADMIN"
        self.client.headers.pop("Authorization", None)
        result = self.request("POST", "/user/signin", json={
            "email": self.env[prefix + "_EMAIL"], "password": self.env[prefix + "_PASSWORD"]})
        token = result["data"]["session"]["access_token"]
        self.client.headers["Authorization"] = "Bearer " + token
        return result["data"]["user"]

    def identity(self) -> None:
        self.login(admin=True)
        tenants = self.request("POST", "/tenants/tenant-list", json={"page": 1, "page_size": 100})["data"]
        tenant = next((x for x in tenants if x["tenant_name"] == self.env["SHENRU_TENANT_NAME"]), None)
        if tenant is None:
            tenant = self.request("POST", "/tenants", json={"tenant_name": self.env["SHENRU_TENANT_NAME"],
                                                            "skill_names": [], "locale": "zh"})["data"]
            self.log("已创建慎入租户。")
        else:
            self.log("复用慎入租户。")
        self.tenant_id = tenant["tenant_id"]
        users = self.request("POST", "/users/list", json={"tenant_id": self.tenant_id})["data"]
        user = next((x for x in users if x.get("username") == self.env["SHENRU_ADMIN_EMAIL"]), None)
        if user is None:
            invitations = self.request("POST", "/invitations/list", json={"tenant_id": self.tenant_id,
                                                                         "page": 1, "page_size": 100})["data"]["items"]
            invitation = next((x for x in invitations if x["code_type"] == "ADMIN_INVITE"), None)
            if invitation is None:
                invitation = self.request("POST", "/invitations", json={"tenant_id": self.tenant_id,
                                           "code_type": "ADMIN_INVITE", "capacity": 1})["data"]
            self.request("POST", "/user/signup", json={"email": self.env["SHENRU_ADMIN_EMAIL"],
                         "password": self.env["SHENRU_ADMIN_PASSWORD"], "invite_code": invitation["invitation_code"],
                         "auto_login": False})
            self.log("已创建租户管理员；新口令仅保存至 secrets 环境文件。")
        self.user = self.login()
        self.report["tenant_id"] = self.tenant_id
        self.log("租户管理员登录成功。")

    def ollama_alias(self, source: str, ctx: int) -> str:
        """复用本地权重，固定 Ollama 上下文。"""
        ollama = self.env["SHENRU_OLLAMA_URL"].rstrip("/")
        alias = self.env.get("SHENRU_NEXENT_MODEL", "shenru-nexent-qwen35:9b-24k")
        tags = self.client.get(ollama + "/api/tags").json()["models"]
        if source not in {x["name"] for x in tags}:
            raise RuntimeError(f"缺少已有模型：{source}；配置脚本不自动下载。")
        present = alias in {x["name"] for x in tags}
        shown = self.client.post(ollama + "/api/show", json={"model": alias}).json() if present else {}
        if not present or not re.search(r"num_thread\s+4\b", shown.get("parameters", "")):
            response = self.client.post(ollama + "/api/create", json={"model": alias, "from": source,
                "parameters": {"num_ctx": ctx, "num_thread": 4, "num_batch": 64, "temperature": 0}, "stream": False})
            response.raise_for_status()
            self.log(f"复用 {source} 的本地权重，建立上下文为 {ctx} 的模型别名 {alias}。")
        shown = self.client.post(ollama + "/api/show", json={"model": alias}).json()
        if not re.search(r"num_ctx\s+" + str(ctx) + r"\b", shown.get("parameters", "")):
            raise RuntimeError("已有模型别名的上下文与配置不一致，请选择新的 SHENRU_NEXENT_MODEL。")
        save_missing(self.env_file, self.env, {"SHENRU_NEXENT_MODEL": alias})
        return alias

    def models(self) -> None:
        source = self.env["SHENRU_LLM_MODEL"]
        ctx = int(self.env["SHENRU_NUM_CTX"])
        output_tokens = int(self.env["SHENRU_OUTPUT_TOKENS"])
        local = self.backend == "ollama"
        alias = self.ollama_alias(source, ctx) if local else source
        records = self.request("GET", "/model/list")["data"]
        definitions = [
            {"model_type": "llm", "model_name": alias, "display_name": self.llm_display,
             "context_window_tokens": ctx, "max_input_tokens": ctx - output_tokens, "max_output_tokens": output_tokens,
             "default_output_reserve_tokens": output_tokens, "temperature": 0,
             "extra_params": {"__custom__": chat_options(self.backend, self.env.get("SHENRU_REASONING_EFFORT"))}},
        ]
        if local:
            definitions.append({"model_type": "embedding", "model_name": self.env["SHENRU_EMBEDDING_MODEL"],
                                "display_name": "慎入本地向量", "expected_chunk_size": 600,
                                "maximum_chunk_size": 1000, "chunk_batch": 1})
        # 仅在选型已确认并显式配置时启用视觉模型。
        if local and self.env.get("SHENRU_VLM_MODEL"):
            vlm = self.env["SHENRU_VLM_MODEL"]
            # 推荐视觉权重与当前对话权重相同，复用已固定上下文的别名，避免重复驻留。
            vlm = alias if vlm == source else vlm
            vlm_ctx = ctx if vlm == alias else int(self.env.get("SHENRU_VLM_NUM_CTX", "4096"))
            definitions.append({"model_type": "vlm", "model_name": vlm,
                "display_name": "慎入本地视觉", "context_window_tokens": vlm_ctx,
                "max_input_tokens": vlm_ctx - 2048, "max_output_tokens": 2048,
                "default_output_reserve_tokens": 2048,
                "extra_params": {"__custom__": chat_options(self.backend, "none")}})
        self.model_records = {}
        for spec in definitions:
            spec = {"model_factory": "OpenAI-API-Compatible", "base_url": self.env["SHENRU_LLM_BASE_URL"],
                    "api_key": self.env["SHENRU_LLM_API_KEY"], "timeout_seconds": 900,
                    "concurrency_limit": 1, **spec}
            if spec["model_type"] == "embedding":
                spec["base_url"] += "/embeddings"
            old = next((x for x in records if x["display_name"] == spec["display_name"]), None)
            self.log(f"正在{'验证并复用' if old else '验证并添加'}模型：{spec['model_name']}。")
            probe = self.request("POST", "/model/temporary_healthcheck", json=spec)["data"]
            self.report.setdefault("model_probes", []).append(probe)
            if not probe.get("connectivity"):
                self.log("模型连通性未通过，等待 20 秒后串行重试。")
                time.sleep(20)
                probe = self.request("POST", "/model/temporary_healthcheck", json=spec)["data"]
                self.report["model_probes"].append(probe)
            if not probe.get("connectivity"):
                raise RuntimeError(f"模型连通性失败：{spec['model_name']}，{probe.get('error')}")
            if local:
                ollama = self.env["SHENRU_OLLAMA_URL"].rstrip("/")
                self.report.setdefault("ollama_loaded", []).append(self.client.get(ollama + "/api/ps").json())
            spec["connect_status"] = "available"
            if old is None:
                self.request("POST", "/model/create", json=spec)
            else:
                self.request("POST", "/model/update", params={"display_name": spec["display_name"]}, json=spec)
            latest = self.request("GET", "/model/list")["data"]
            record = next(x for x in latest if x["display_name"] == spec["display_name"])
            self.model_records[spec["model_type"]] = record
        self.set_defaults()
        self.report["models"] = [{k: v for k, v in x.items() if k not in ("api_key", "access_token")}
                                 for x in self.model_records.values()]
        self.log("已保存基础模型和向量模型。" if local else "已保存对话模型。")

    def set_defaults(self) -> None:
        config = self.request("GET", "/config/load_config")["config"]
        for kind, record in self.model_records.items():
            config["models"][kind] = {"id": record["model_id"], "name": record["model_name"],
                "displayName": record["display_name"], "apiConfig": {"apiKey": self.env["SHENRU_LLM_API_KEY"],
                "modelUrl": record["base_url"]}}
        app = config["app"]
        config["app"] = {"iconType": app["icon"]["type"], "iconKey": app["icon"]["iconKey"],
                          "modelEngineEnabled": app.get("modelEngineEnabled", False)}
        for entry in config["models"].values():
            fallback = "" if self.backend == "ollama" else entry.get("modelName", "")
            entry["modelName"] = entry.pop("name", fallback)
        self.request("POST", "/config/save_config", json=config)

    def mcp(self) -> None:
        rows = self.request("GET", "/mcp/list")["remote_mcp_server_list"]
        self.mcp_records = []
        for kind, title in [("ASSETS", "资产"), ("KG", "图谱"), ("DECISION", "决策")]:
            name = "shenru-" + kind.lower()
            url = self.env[f"SHENRU_MCP_{kind}_URL"]
            probe = self.request("POST", "/mcp/test-connection", json={"server_url": url})
            self.report.setdefault("mcp_probes", []).append({"url": url, "result": probe})
            old = next((x for x in rows if x["remote_mcp_server_name"] == name), None)
            if old is None:
                self.request("POST", "/mcp/add", json={"name": name, "server_url": url,
                    "description": f"慎入·{title}服务", "enabled": True})
                rows = self.request("GET", "/mcp/list")["remote_mcp_server_list"]
                old = next(x for x in rows if x["remote_mcp_server_name"] == name)
            listing = self.request("GET", "/mcp/tools", params={"mcp_id": old["mcp_id"]})
            if not listing["tools"]:
                raise RuntimeError(f"{name} 未列出工具。")
            self.request("POST", "/mcp/refresh-tools", params={"mcp_id": old["mcp_id"]})
            self.request("GET", "/mcp/healthcheck", params={"mcp_id": old["mcp_id"]})
            self.mcp_records.append({"name": name, "mcp_id": old["mcp_id"], "url": url, "tools": listing["tools"]})
            self.log(f"MCP {title} 已连接，共 {len(listing['tools'])} 个工具。")
        self.report["mcp"] = self.mcp_records
        self.request("GET", "/tool/scan_tool")
        self.log("已同步 MCP 工具到智能体可选工具目录。")

    def skills(self) -> None:
        """技能按压缩包上传：SKILL.md 是短指南，同目录的 reference.md 等是按需读取的附属文件。"""
        import io
        import zipfile
        self.skill_records = []
        state_path = ROOT / "nexent/evidence/skill-packages.json"
        state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.exists() else {}
        rows = self.request("GET", "/skills")["skills"]
        for path in sorted((ROOT / "skills").glob("*/SKILL.md")):
            content = path.read_text(encoding="utf-8")
            name = re.search(r"^name:\s*(.+)$", content, re.M).group(1).strip()
            files = sorted(p for p in path.parent.rglob("*") if p.is_file())
            digest = hashlib.sha256(b"".join(p.relative_to(path.parent).as_posix().encode() + b"\0" + p.read_bytes() for p in files)).hexdigest()
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for p in files:
                    zf.write(p, f"{name}/{p.relative_to(path.parent).as_posix()}")
            package = (f"{name}.zip", buf.getvalue(), "application/zip")
            old = next((x for x in rows if x["name"] == name), None)
            if old is None:
                self.request("POST", "/skills/upload", files={"file": package}, data={"skill_name": name, "source": "custom"})
            elif state.get(name) != digest:
                self.request("PUT", f"/skills/{name}/upload", files={"file": package})
            state[name] = digest
            rows = self.request("GET", "/skills")["skills"]
            self.skill_records.append(next(x for x in rows if x["name"] == name))
            self.log(f"技能已就绪：{name}（{len(files)} 个文件）。")
        write_json(state_path, state)
        self.report["skills"] = [{"name": x["name"], "skill_id": x["skill_id"]} for x in self.skill_records]

    def knowledge(self) -> None:
        """串行上传与入库，按实际状态恢复；失败文件留在平台供排查。"""
        started = time.monotonic()
        embedding = next(x for x in self.request("GET", "/model/list")["data"]
                         if x["display_name"] == "慎入本地向量")
        name = "有限空间法规与指导材料"
        indices = self.request("GET", "/indices", params={"include_stats": "true"}).get("indices_info", [])
        record = next((x for x in indices if x["display_name"] == name), None)
        if record is None:
            self.request("POST", "/indices/" + name, json={"embedding_model_id": embedding["model_id"],
                         "preserve_source_file": True}, params={"embedding_dim": embedding["max_tokens"]})
            indices = self.request("GET", "/indices", params={"include_stats": "true"})["indices_info"]
            record = next(x for x in indices if x["display_name"] == name)
            self.log("已创建知识库：有限空间法规与指导材料。")
        self.index_name = record["name"]
        raw = Path(self.env["SHENRU_RAW_DIR"]) / "regulations"
        files = [(p, p.name) for p in sorted((ROOT / "data/seed/norms").glob("*.md"))]
        files += [(raw / "gb46768-2025/text.md", "GB46768-2025-正文.md"),
                  (raw / "manual-2020-299/att1.pdf", "有限空间作业安全指导手册-2020.pdf"),
                  (raw / "leaflets-2020-299/att1.pdf", "有限空间作业安全宣传图册-2020.pdf")]
        for folder in ["visual-002", "visual-008"]:
            pictures = sorted(p for p in (raw / folder).rglob("*") if p.suffix.lower() in (".jpg", ".png", ".jpeg"))
            if pictures:
                files.append((pictures[0], folder + "-" + pictures[0].name))
        manifest_path = ROOT / "nexent/evidence/knowledge-files.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.exists() else {}
        failures = []
        skipped = []
        for path, filename in files:
            if not path.is_file():
                # 原始资料目录不全（例如只解压了代码包）时跳过这一份，知识库少一份参考资料，不影响智能体的工具
                skipped.append({"file": filename, "source_path": str(path), "reason": "文件不存在，已跳过"})
                self.log(f"找不到 {path}，跳过：{filename}（原始资料的获取方式见 README）。")
                continue
            item_started = time.monotonic()
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            existing = self.request("GET", f"/indices/{self.index_name}/files")["files"]
            item = next((x for x in existing if x["file"] == filename), None)
            previous = manifest.get(filename, {})
            if path.suffix.lower() in (".jpg", ".jpeg", ".png"):
                skipped.append({"file": filename, "source_path": str(path), "sha256": digest,
                    "reason": "补充任务允许跳过图片：此前两张图片均 PROCESS_FAILED；平台返回 fast 策略不支持图片，保留失败对象，不再重复处理。",
                    "previous_platform_status": item})
                self.log(f"按补充说明跳过图片：{filename}，保留原失败回执。")
                continue
            if previous.get("sha256") and previous["sha256"] != digest:
                filename = f"{path.stem}-{digest[:8]}{path.suffix}"
                item = next((x for x in existing if x["file"] == filename), None)
                previous = manifest.get(filename, {})
                self.log(f"源文件更新，保留旧版并使用版本文件名：{filename}。")
            if item is None:
                self.log(f"上传并处理：{filename}。")
                uploaded = self.request("POST", "/file/upload",
                    files={"file": (filename, path.read_bytes(), mimetypes.guess_type(filename)[0] or "application/octet-stream")},
                    data={"destination": "minio", "folder": "knowledge", "index_name": self.index_name})
                entry = uploaded["file_records"][0]
                item = {"file_id": entry["file_id"], "path_or_url": uploaded["uploaded_file_paths"][0],
                        "file": uploaded["uploaded_filenames"][0], "status": "UPLOADED"}
            if item["status"] in ("UPLOADED", "WAIT_FOR_PROCESSING", "PROCESS_FAILED", "FORWARD_FAILED", "FAILED"):
                self.request("POST", "/file/process", json={"files": [{"path_or_url": item["path_or_url"],
                    "filename": item["file"], "file_id": item.get("file_id")}], "index_name": self.index_name,
                    "destination": "minio", "chunking_strategy": "basic"})
                item = {**item, "status": "WAIT_FOR_PROCESSING"}
            deadline = time.monotonic() + int(self.env.get("SHENRU_INGEST_TIMEOUT", "1800"))
            while item["status"] not in ("COMPLETED", "PROCESS_FAILED", "FORWARD_FAILED", "FAILED"):
                if time.monotonic() >= deadline:
                    item = {**item, "status": "WAIT_TIMEOUT", "error_reason": "等待处理完成超时，未取消后台任务"}
                    break
                time.sleep(5)
                rows = self.request("GET", f"/indices/{self.index_name}/files")["files"]
                item = next(x for x in rows if x["file"] == filename)
            manifest[filename] = {"source_path": str(path), "sha256": digest, "index_name": self.index_name,
                "seconds": round(time.monotonic() - item_started, 3), "platform": item,
                "previous_attempts": previous.get("previous_attempts", []) +
                ([{k: v for k, v in previous.items() if k != "previous_attempts"}] if previous else [])}
            write_json(manifest_path, manifest)
            self.log(f"{filename}：{item['status']}，分块 {item.get('chunk_count', 0)}。")
            if item["status"] != "COMPLETED":
                failures.append(filename)
                if len(failures) >= 2:
                    raise RuntimeError("连续两份文件入库失败，已保存证据；修复或等待模型就绪后重新执行，不继续堆积请求。")
        search = self.request("POST", "/indices/search/hybrid", json={"query": "监护人职责",
                       "index_names": [self.index_name], "top_k": 5, "weight_accurate": 0.5})
        write_json(ROOT / "nexent/evidence/knowledge-search.json", search)
        chunks = self.request("POST", f"/indices/{self.index_name}/chunks", params={"page": 1, "page_size": 1})
        self.report["knowledge"] = {"index_name": self.index_name, "name": name, "files": len(files),
            "chunks": chunks["total"], "seconds": round(time.monotonic() - started, 3), "failures": failures,
            "search_hits": len(search["results"]), "skipped_images": skipped,
            "completed_sources": len(files) - len(skipped) - len(failures)}
        write_json(ROOT / "nexent/evidence/knowledge-summary.json", self.report["knowledge"])
        if failures or not search["results"]:
            raise RuntimeError(f"知识库尚未全部验收：失败文件 {failures}，检索命中 {len(search['results'])}。")

    def agent(self) -> None:
        # 每题独立会话；避免历史回答的自动记忆将“同样情况”误接到别的题。
        before_memory = self.request("GET", "/memory/config/load")
        if before_memory.get("MEMORY_SWITCH", "Y") != "N":
            self.request("POST", "/memory/config/set", json={"key": "MEMORY_SWITCH", "value": False})
        self.report["memory_config"] = {"before": before_memory,
            "after": self.request("GET", "/memory/config/load")}
        self.log("本任务账号关闭跨会话记忆检索与抽取；已有记忆保留。")
        model = next(x for x in self.request("GET", "/model/list")["data"] if x["display_name"] == self.llm_display)
        skill_names = {re.search(r"^name:\s*(.+)$", p.read_text(encoding="utf-8"), re.M).group(1).strip()
                       for p in (ROOT / "skills").glob("*/SKILL.md")}
        skills = [x for x in self.request("GET", "/skills")["skills"] if x["name"] in skill_names]
        indices = self.request("GET", "/indices", params={"include_stats": "true"})["indices_info"]
        index = next(x["name"] for x in indices if x["display_name"] == "有限空间法规与指导材料")
        tools = self.request("GET", "/tool/list")
        ours = [x for x in tools if x.get("usage") in ("shenru-assets", "shenru-kg", "shenru-decision")]
        wanted = [t.strip() for t in self.env.get("SHENRU_AGENT_TOOLS", ",".join(AGENT_TOOLS)).split(",") if t.strip()]
        # 精简工具集：本地小模型的系统提示里少放用不上的工具说明；全部工具仍在 MCP 服务上，可随时改绑。
        selected = [x for x in ours if x["name"] in wanted] if wanted != ["all"] else ours + [x for x in tools if x["name"] == "knowledge_base_search"]
        missing = sorted(set(wanted) - {x["name"] for x in selected}) if wanted != ["all"] else []
        if missing:
            raise RuntimeError(f"平台工具目录里没有这些工具：{missing}（先执行 --only mcp 同步工具目录）。")
        sections = prompt_sections(ROOT / "nexent/prompts/shenru-main.md")
        prompt = "\n\n".join("## " + title + "\n\n" + sections[key] for key, title in
                              [("duty", "职责"), ("constraint", "约束"), ("few_shot", "示例")])
        agents = self.request("GET", "/agent/list")
        old = next((x for x in agents if x["name"] == "shenru"), None)
        payload = {"name": "shenru", "display_name": "慎入", "description": "有限空间作业合规认知与进化决策智能体",
            "model_ids": [model["model_id"]], "max_steps": 12,
            "requested_output_tokens": int(self.env["SHENRU_OUTPUT_TOKENS"]),
            "is_main_agent": True, "provide_run_summary": False, "enabled": True, "prompt": prompt,
            "enable_protocol_repair_retry": self.env.get("SHENRU_PROTOCOL_REPAIR", "1") == "1",
            "enabled_tool_ids": [x["tool_id"] for x in selected],
            "skill_instances": [{"skill_id": x["skill_id"], "enabled": True, "config_values": {}} for x in skills],
            "model_params_override": {str(model["model_id"]): {"temperature": 0,
                "extra_params": {"__custom__": chat_options(self.backend, self.env.get("SHENRU_REASONING_EFFORT"))}}},
            "context_policy": {"processing_mode": self.env.get("SHENRU_CONTEXT_POLICY", "passthrough")}, "version_no": 0}
        if old:
            payload["agent_id"] = old["agent_id"]
        result = self.request("POST", "/agent/update", json=payload)
        self.agent_id = result["agent_id"]
        kb_tool = next((x for x in selected if x["name"] == "knowledge_base_search"), None)
        if kb_tool:
            self.request("POST", "/tool/update", json={"agent_id": self.agent_id, "tool_id": kb_tool["tool_id"],
                "params": {"index_names": [index], "top_k": 5, "search_mode": "hybrid", "rerank": False},
                "enabled": True, "version_no": 0})
        readback = self.request("POST", "/agent/search_info", json={"agent_id": self.agent_id, "version_no": 0})
        write_json(ROOT / "nexent/evidence/agent-readback.json", readback)
        self.report["agent_id"] = self.agent_id
        self.log(f"智能体 shenru 已保存并回读：ID={self.agent_id}，{len(selected)} 个工具，{len(skills)} 份技能。")
        current = next(x for x in self.request("GET", "/agent/list") if x["agent_id"] == self.agent_id).get("current_version_no")
        published = self.request("POST", "/agent/search_info", json={"agent_id": self.agent_id,
            "version_no": current}) if current else None
        if published is None or agent_revision(published) != agent_revision(readback):
            released = self.request("POST", f"/agent/{self.agent_id}/publish", json={
                "version_name": "慎入集成验收", "release_note": "由可重复配置脚本建立租户内可用版本。"})
            current = released["version_no"]
            self.log(f"已建立可在对话页使用的版本 {current}。")
        else:
            self.log(f"运行配置未变化，复用已发布版本 {current}。")
        self.report["agent_version"] = current
        write_json(ROOT / "nexent/evidence/agent-published-readback.json", self.request("POST",
            "/agent/search_info", json={"agent_id": self.agent_id, "version_no": current}))

    def inventory(self) -> dict[str, Any]:
        """用资源 ID 对照重复运行，避免把接口成功当成幂等证据。"""
        return {
            "models": [x["model_id"] for x in self.request("GET", "/model/list")["data"]],
            "mcp": [x["mcp_id"] for x in self.request("GET", "/mcp/list")["remote_mcp_server_list"]],
            "skills": [x["skill_id"] for x in self.request("GET", "/skills")["skills"]],
            "agents": [x["agent_id"] for x in self.request("GET", "/agent/list")],
            "indices": self.request("GET", "/indices")["indices"],
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV)
    parser.add_argument("--only", choices=["identity", "models", "mcp", "skills", "knowledge", "agent", "all"], default="all")
    args = parser.parse_args()
    client = Nexent(args.env_file)
    try:
        client.identity()
        client.report["before"] = client.inventory()
        for step in ["models", "mcp", "skills", "knowledge", "agent"]:
            if args.only in (step, "all"):
                getattr(client, step)()
        client.report["after"] = client.inventory()
        client.report["success"] = True
    except Exception as exc:
        client.report["success"] = False
        client.report["error"] = str(exc)
        raise
    finally:
        write_json(ROOT / "nexent/evidence/setup-latest.json", client.report)
        write_json(ROOT / f"nexent/evidence/setup-{datetime.now():%Y%m%d-%H%M%S}.json", client.report)
        client.client.close()


if __name__ == "__main__":
    main()
