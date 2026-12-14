"""保存平台原始导出包，导入一个保留的临时智能体，并核对依赖。"""
from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import io
import json
import zipfile
from pathlib import Path

from setup import DEFAULT_ENV, ROOT, Nexent, write_json


def export_import(client: Nexent, label: str) -> int:
    agents = client.request("GET", "/agent/list")
    source = next(x for x in agents if x["name"] == "shenru")
    response = client.client.post(client.base + "/agent/export", json={"agent_id": source["agent_id"]})
    response.raise_for_status()
    raw = response.content
    skills = []
    if raw[:2] == b"PK":
        extension = "zip"
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            agent = json.loads(archive.read("agent.json"))
            for name in archive.namelist():
                if name.startswith("skills/") and name.endswith(".zip"):
                    skills.append({"skill_name": Path(name).stem,
                                   "skill_zip_base64": base64.b64encode(archive.read(name)).decode("ascii")})
    else:
        extension = "json"
        payload = response.json()
        agent = payload.get("data", payload)
    # 平台原件完整保留；发现真实凭据时拒绝落入仓库，而不是偷偷修改导出包。
    serialized = json.dumps(agent, ensure_ascii=False)
    for key, value in client.env.items():
        if len(value) > 12 and any(word in key.upper() for word in ("PASSWORD", "TOKEN", "SECRET", "API_KEY")):
            if value in serialized:
                raise RuntimeError(f"平台导出包含敏感配置 {key}，未写入仓库。")
    destination = ROOT / "nexent/export" / f"shenru-{label}.{extension}"
    if destination.exists() and destination.read_bytes() != raw:
        raise FileExistsError("同名导出已有不同内容，请使用新的 --label。")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(raw)
    imported_name = "shenru_importcheck_" + label.replace("-", "_")
    existing = next((x for x in agents if x["name"] == imported_name), None)
    request = copy.deepcopy(agent)
    root_id = str(request["agent_id"])
    request["agent_info"][root_id]["name"] = imported_name
    request["agent_info"][root_id]["display_name"] = "慎入导入验证 " + label
    if existing:
        imported_id = existing["agent_id"]
    else:
        result = client.request("POST", "/agent/import", json={"agent_info": request, "force_import": False,
            "skills": skills, "skill_resolutions": [{"skill_name": x["skill_name"], "action": "use_existing"} for x in skills]})
        imported_id = result["agent_id"]
    original = client.request("POST", "/agent/search_info", json={"agent_id": source["agent_id"], "version_no": 0})
    readback = client.request("POST", "/agent/search_info", json={"agent_id": imported_id, "version_no": 0})
    def tool_bindings(record):
        return {x["name"]: {p["name"]: p.get("default") for p in x.get("params", [])}
                for x in record["tools"] if x["enabled"]}

    def skill_bindings(record):
        return {x["skill_id"]: x.get("config_values") or {} for x in record["skills"] if x["enabled"]}

    checks = {"prompt_equal": original["prompt"] == readback["prompt"],
              "tools_equal": tool_bindings(original) == tool_bindings(readback),
              "skills_equal": skill_bindings(original) == skill_bindings(readback),
              "models_equal": original["model_ids"] == readback["model_ids"],
              "run_settings_equal": all(original.get(k) == readback.get(k) for k in
                  ("max_steps", "requested_output_tokens", "context_policy", "model_params_override"))}
    write_json(ROOT / "nexent/export" / f"importcheck-{label}.json", {
        "source_agent_id": source["agent_id"], "imported_agent_id": imported_id,
        "name": imported_name, "sha256": hashlib.sha256(raw).hexdigest(),
        "checks": checks,
        "source": original, "imported": readback, "skills_packaged": [x["skill_name"] for x in skills]})
    if not all(checks.values()):
        raise RuntimeError(f"导入后的配置存在差异：{checks}")
    print(f"平台原件已保存：{destination.name}；导入验证智能体 ID={imported_id}，已保留。", flush=True)
    return imported_id


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV)
    parser.add_argument("--label", required=True)
    args = parser.parse_args()
    client = Nexent(args.env_file)
    client.login()
    export_import(client, args.label)
    client.client.close()


if __name__ == "__main__":
    main()
