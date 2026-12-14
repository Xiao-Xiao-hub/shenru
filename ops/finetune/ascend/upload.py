# 2026-11-23 至 24 日 已验证从 Mac 调度 910B 工作盘直传贵阳一私有 OBS。
"""Mac 端私有 OBS 分段上传协调器。输入为 Notebook 产物字节数与 SHA-256 清单。"""

import argparse
import json
import logging
import os
import sys
import time
from contextlib import closing
from pathlib import Path

from obs import ObsClient, CompletePart, CompleteMultipartUploadRequest
from notebook_input import submit


def response(result, expected):
    if result.status not in expected:
        raise RuntimeError(f"OBS HTTP {result.status} {result.errorCode}")
    return result.body


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("manifest", type=Path)
    ap.add_argument("--bucket", required=True)
    ap.add_argument("--release", choices=["v0", "v1", "v2", "b2c"], default="v0")
    ap.add_argument("--instance", required=True)
    ap.add_argument("--state", type=Path, required=True)
    args = ap.parse_args()
    region = "cn-southwest-2"
    assert args.bucket.startswith("ict-shenru-ft")
    delivery = json.loads(args.manifest.read_text())["delivery"]
    state = json.loads(args.state.read_text()) if args.state.exists() else {}
    part_size = 64 * 1024**2
    with closing(
        ObsClient(
            access_key_id=os.environ["HUAWEI_CLOUD_AK"],
            secret_access_key=os.environ["HUAWEI_CLOUD_SK"],
            server=f"https://obs.{region}.myhuaweicloud.com",
        )
    ) as obs:
        acl = response(obs.getBucketAcl(args.bucket), {200})
        assert all(
            g.grantee.grantee_id == acl.owner.owner_id and not g.grantee.group
            for g in acl.grants
        )
        pending = {}
        jobs = []
        for name, meta in delivery.items():
            assert Path(name).name == name
            key = args.release + "/" + name
            head = obs.getObjectMetadata(args.bucket, key)
            if head.status == 200:
                assert (
                    state.get(name, {}).get("sha256") == meta["sha256"]
                    and head.body.contentLength == meta["bytes"]
                )
                continue
            response(head, {404})
            if name not in state:
                upload = response(
                    obs.initiateMultipartUpload(
                        args.bucket,
                        key,
                        acl="private",
                        storageClass="STANDARD",
                        metadata={"sha256": meta["sha256"]},
                    ),
                    {200},
                ).uploadId
                state[name] = dict(upload=upload, sha256=meta["sha256"])
                tmp = args.state.with_suffix(".tmp")
                tmp.write_text(json.dumps(state))
                tmp.replace(args.state)
            assert state[name]["sha256"] == meta["sha256"]
            upload = state[name]["upload"]
            parts = (
                response(
                    obs.listParts(args.bucket, key, upload, maxParts=1000), {200}
                ).parts
                or []
            )
            existing = {p.partNumber: p.size for p in parts}
            needed = {}
            for number, offset in enumerate(range(0, meta["bytes"], part_size), 1):
                length = min(part_size, meta["bytes"] - offset)
                needed[number] = length
                if existing.get(number) == length:
                    continue
                url = obs.createSignedUrl(
                    "PUT",
                    args.bucket,
                    key,
                    expires=7200,
                    queryParams={"partNumber": str(number), "uploadId": upload},
                ).signedUrl
                jobs.append(
                    dict(name=name, part=number, length=length, offset=offset, url=url)
                )
            pending[name] = (key, upload, needed)
        if jobs:
            submit(jobs, region, args.instance, args.release)
            print("已交接分段", len(jobs), flush=True)
        deadline = time.monotonic() + 25 * 60
        seen = set()
        while pending:
            for name, (key, upload, needed) in list(pending.items()):
                parts = (
                    response(
                        obs.listParts(args.bucket, key, upload, maxParts=1000), {200}
                    ).parts
                    or []
                )
                counts = {p.partNumber: p.size for p in parts}
                for part in counts:
                    if (name, part) not in seen:
                        seen.add((name, part))
                        deadline = time.monotonic() + 25 * 60
                if counts != needed:
                    continue
                crc = [
                    CompletePart(partNum=p.partNumber, etag=p.etag)
                    for p in sorted(parts, key=lambda p: p.partNumber)
                ]
                response(
                    obs.completeMultipartUpload(
                        args.bucket, key, upload, CompleteMultipartUploadRequest(crc)
                    ),
                    {200},
                )
                actual = response(
                    obs.getObjectMetadata(args.bucket, key), {200}
                ).contentLength
                assert actual == delivery[name]["bytes"]
                print("对象完成", name, actual, flush=True)
                del pending[name]
            if pending and time.monotonic() >= deadline:
                raise TimeoutError("分段无进展")
            if pending:
                time.sleep(12)


if __name__ == "__main__":
    logging.disable(logging.CRITICAL)
    try:
        main()
    except Exception as exc:
        # 网络异常的默认字符串可能含请求 URL。
        detail = (
            str(exc)
            if isinstance(exc, RuntimeError) and str(exc).startswith("OBS HTTP")
            else ""
        )
        sys.exit(f"上传失败 {type(exc).__name__} {detail}")
