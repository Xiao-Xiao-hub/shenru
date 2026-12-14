# 2026-11-23 已验证从 Mac 向贵阳一 ModelArts 910B 实例交接内存授权。
"""从 Mac 的 IAM 凭据连接指定 Notebook 的鉴权入口，通过无回显内核输入把分段授权送进后台上传进程。"""

import json
import os
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import requests
import websocket
from huaweicloudsdkcore.auth.credentials import BasicCredentials, GlobalCredentials
from huaweicloudsdkcore.sdk_request import SdkRequest
from huaweicloudsdkcore.signer.signer import Signer
from huaweicloudsdkiam.v3 import IamClient, KeystoneListAuthProjectsRequest
from huaweicloudsdkiam.v3.region.iam_region import IamRegion


def submit(jobs, region, instance, release="v0"):
    assert release in ("v0", "v1", "v2", "b2c")
    ak, sk = (os.environ[k] for k in ("HUAWEI_CLOUD_AK", "HUAWEI_CLOUD_SK"))
    iam = (
        IamClient.new_builder()
        .with_credentials(GlobalCredentials(ak, sk))
        .with_region(IamRegion.value_of(region))
        .build()
    )
    project = next(
        p.id
        for p in iam.keystone_list_auth_projects(
            KeystoneListAuthProjectsRequest()
        ).projects
        if p.name == region
    )
    host = f"modelarts.{region}.myhuaweicloud.com"
    path = f"/v1/{project}/notebooks/{instance}"
    request = Signer(BasicCredentials(ak, sk, project)).sign(
        SdkRequest(
            method="GET",
            schema="https",
            host=host,
            resource_path=path,
            query_params=[],
            header_params={"Content-Type": "application/json"},
            body="",
        )
    )
    detail = requests.get(
        f"https://{host}{path}", headers=request.header_params, timeout=25
    ).json()
    assert detail["id"] == instance and detail["status"] == "RUNNING"
    parsed = urlsplit(detail["url"])
    assert parsed.scheme == "https" and parsed.hostname.endswith(
        (".huaweicloud.com", ".myhuaweicloud.com", ".huawei.com")
    )
    base = urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path.split("/lab")[0].rstrip("/"), "", "")
    )
    session = requests.Session()
    session.headers["Authorization"] = "token " + detail["token"]
    session.get(base + "/lab", params={"token": detail["token"]}, timeout=20)
    session.headers.update(
        {
            "X-XSRFToken": session.cookies["_xsrf"],
            "Referer": base + "/lab",
            "Origin": "https://" + parsed.netloc,
        }
    )
    response = session.post(
        base + "/api/kernels", json={"name": "pytorch-2.10.0"}, timeout=25
    )
    assert response.status_code == 201
    kernel = response.json()["id"]
    sid = str(uuid4())

    def message(kind, channel, content, parent=None):
        return json.dumps(
            dict(
                header=dict(
                    msg_id=str(uuid4()),
                    username="ict-" + release,
                    session=sid,
                    date=datetime.now(timezone.utc).isoformat(),
                    msg_type=kind,
                    version="5.3",
                ),
                parent_header=parent or {},
                metadata={},
                channel=channel,
                content=content,
            )
        )

    try:
        sock = websocket.create_connection(
            base.replace("https://", "wss://", 1)
            + f"/api/kernels/{kernel}/channels?session_id={sid}",
            header=["Authorization: " + session.headers["Authorization"]],
            origin=session.headers["Origin"],
            cookie="; ".join(f"{k}={v}" for k, v in session.cookies.items()),
            timeout=60,
        )
        code = """import getpass, subprocess, os
from pathlib import Path
d=Path('/home/ma-user/work/ft-RELEASE')
packet=getpass.getpass('OBS')
with (d/'upload-worker.log').open('ab') as log:
    child=subprocess.Popen(['bash','-c','python upload_parts.py; echo $? > upload.rc'], cwd=d,
        stdin=subprocess.PIPE, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    child.stdin.write(packet.encode())
    child.stdin.close()
del packet
print('worker-started')""".replace("RELEASE", release)
        msg = message(
            "execute_request",
            "shell",
            dict(
                code=code,
                silent=False,
                store_history=False,
                user_expressions={},
                allow_stdin=True,
                stop_on_error=True,
            ),
        )
        sock.send(msg)
        mid = json.loads(msg)["header"]["msg_id"]
        started = False
        while True:
            frame = json.loads(sock.recv())
            if frame.get("parent_header", {}).get("msg_id") != mid:
                continue
            kind = frame["header"]["msg_type"]
            if kind == "input_request":
                sock.send(
                    message(
                        "input_reply",
                        "stdin",
                        {"value": json.dumps(jobs)},
                        frame["header"],
                    )
                )
            if kind == "stream" and "worker-started" in frame["content"]["text"]:
                started = True
            if kind == "error":
                raise RuntimeError("后台进程交接失败")
            if kind == "status" and frame["content"]["execution_state"] == "idle":
                break
        if not started:
            raise RuntimeError("未确认后台上传进程")
        sock.close()
    finally:
        session.delete(base + "/api/kernels/" + kernel, timeout=25)
