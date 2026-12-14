# 910B 真机已验证（2026-11-23，贵阳一，单卡 910B4；本阶段使用保留的 ModelArts 工作盘）。
"""Notebook 端从标准输入接收短时分段授权，仅读取工作盘成品，日志只写对象、分段及返回码。"""

import concurrent.futures
import json
import sys
import time
from pathlib import Path

import requests


def upload(entry):
    file = Path("export") / entry["name"]
    with file.open("rb") as stream:
        stream.seek(entry["offset"])
        data = stream.read(entry["length"])
    if len(data) != entry["length"]:
        raise RuntimeError("源文件大小已变化")
    status = 0
    for attempt in range(4):
        try:
            result = requests.put(
                entry["url"], data=data, timeout=(15, 150), allow_redirects=False
            )
            status = result.status_code
            if status == 200:
                return dict(
                    name=file.name, part=entry["part"], bytes=len(data), status=status
                )
        except requests.RequestException:
            status = 0
        time.sleep(2**attempt)
    raise RuntimeError(f"分段 {file.name} {entry['part']} 失败，HTTP {status}")


if __name__ == "__main__":
    jobs = json.load(sys.stdin)
    with (
        concurrent.futures.ThreadPoolExecutor(3) as pool,
        Path("upload-progress.jsonl").open("a") as log,
    ):
        futures = [pool.submit(upload, item) for item in jobs]
        for future in concurrent.futures.as_completed(futures):
            print(json.dumps(future.result()), file=log, flush=True)
