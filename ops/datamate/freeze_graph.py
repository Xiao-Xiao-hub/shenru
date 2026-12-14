"""确认双文件建图完成，冻结 GraphML，再把地方标准加入同一检索库。"""
import argparse
from pathlib import Path
import json
import subprocess
import time

import httpx
from prepare_kb import data


def wait_for_files(client, route, expected, deadline):
    while time.monotonic() < deadline:
        rows = data(client.get(route))["content"]
        statuses = {f["fileName"]: f["status"] for f in rows}
        if set(statuses) != expected:
            raise ValueError("知识库中的文件清单与待验证清单不一致")
        if any("FAIL" in status for status in statuses.values()):
            raise RuntimeError(f"建图失败：{statuses}")
        if all(status == "PROCESSED" for status in statuses.values()):
            return
        time.sleep(3)
    raise TimeoutError("等待法规处理超时，可在同一状态文件上重试")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("state", type=Path)
    p.add_argument("snapshot", type=Path)
    p.add_argument("--server", default="http://localhost:8080")
    args = p.parse_args()
    state = json.loads(args.state.read_text())
    client = httpx.Client(base_url=args.server.rstrip("/") + "/api/", timeout=120)
    route = f"knowledge-base/{state['kb']}/files"
    names = [f["fileName"] for f in state["files"]]
    existing = data(client.get(route))["content"]
    if {f["fileName"] for f in existing} == set(names[:2]):
        wait_for_files(client, route, set(names[:2]), time.monotonic() + 3600)
        source = f"/data/rag_storage/{state['name']}/graph_chunk_entity_relation.graphml"
        graphml = subprocess.check_output(["docker", "exec", "datamate-backend-python", "cat", source])
        if args.snapshot.exists() and args.snapshot.read_bytes() != graphml:
            raise ValueError("目标路径已有不同的图谱快照")
        args.snapshot.write_bytes(graphml)
        data(client.post(route, json={"files": state["files"][2:], "chunkSize": 2000, "overlapSize": 0}))
    elif not args.snapshot.is_file():
        raise ValueError("第三份文件已加入，无法从当前图谱恢复双文件快照")
    wait_for_files(client, route, set(names), time.monotonic() + 3600)
