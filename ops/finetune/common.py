"""各阶段共用的逐条原子检查点与费用账。用 python -m ops.finetune.<阶段> 运行。"""

import argparse
import hashlib
import json
import os
import sqlite3
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / "dist/finetune"
PILOT = ROOT / "data/finetune/pilot"
DS = "deepseek-flash"
GLM = "glm-5.3"


def dump(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(dump(value) + "\n")
    tmp.replace(path)


def rows(stage):
    return [json.loads(p.read_text()) for p in sorted((WORK / stage).glob("*.json"))]


def parse(description, online=False):
    ap = argparse.ArgumentParser(description=description)
    ap.add_argument("--limit", type=int, default=20, help="候选编号上限，首批20")
    ap.add_argument("--dry-run", action="store_true", help="读取已有输入并打印配置")
    if online:
        ap.add_argument("--teacher", choices=[DS, GLM, "both"], default="both")
    return ap.parse_args()


def active(a, row, stage):
    return (
        row["index"] < a.limit
        and getattr(a, "teacher", "both") in ("both", row["teacher"])
        and not (WORK / stage / (row["id"] + ".json")).exists()
    )


def record(stage, row):
    save(WORK / stage / (row["id"] + ".json"), row)


_thread_http = threading.local()
_balance_exhausted = threading.Event()


def billing_factor(instant):
    # 本批运行日期非中国法定节假日。其他工作日用高峰价作保守上界。
    local = instant.astimezone(ZoneInfo("Asia/Shanghai"))
    peak = local.weekday() < 5 and (9 <= local.hour < 12 or 14 <= local.hour < 18)
    return 1.0 if peak else 0.5


class MissingResponse(LookupError):
    """只读恢复时，本次请求没有已保存的响应。"""


def request(model, stage, item, messages, limit, tools=None):
    # SQLite 写事务串行预留不同进程和线程的在途费用。
    # 若响应或 usage 丢失，保留整笔预留；永远不按零元重试。
    if model != DS:
        raise ValueError("本阶段训练数据只允许 deepseek-flash")
    url = "https://api.deepseek.com/v1"
    rates = (2, 0.04, 8)
    body = {
        "model": model,
        "temperature": 0,
        "messages": messages,
        "max_tokens": limit,
        "thinking": {"type": "disabled"},
    }
    if tools:
        body["tools"] = tools
    signature = sha(dump(body))
    cache = WORK / "requests" / (signature + ".json")
    if cache.exists():
        return json.loads(cache.read_text())
    if os.environ.get("FINETUNE_CACHE_ONLY") == "1":
        raise MissingResponse(signature)
    key = os.environ["DEEPSEEK_API_KEY"]
    # UTF-8 每字节一 token 的上界，另预留角色、工具协议、服务端开销。
    reserve = ((len(dump(body).encode()) + 4096) * rates[0] + limit * rates[2]) / 1e6
    WORK.mkdir(parents=True, exist_ok=True)
    if not hasattr(_thread_http, "session"):
        _thread_http.session = requests.Session()
    with sqlite3.connect(WORK / "usage.sqlite", timeout=60) as db:
        db.execute("BEGIN IMMEDIATE")
        db.execute(
            "CREATE TABLE IF NOT EXISTS usage (id INTEGER PRIMARY KEY, item, stage, model, state, amount REAL, tokens, seconds REAL)"
        )
        if "started" not in {c[1] for c in db.execute("pragma table_info(usage)")}:
            db.execute("ALTER TABLE usage ADD COLUMN started TEXT")
        db.execute(
            "CREATE TABLE IF NOT EXISTS finalized (item TEXT PRIMARY KEY, dialogues INTEGER)"
        )
        if (
            item.startswith("V1")
            and not db.execute("select 1 from usage limit 1").fetchone()
        ):
            raise RuntimeError(
                "续作需要恢复累计费用账 dist/finetune/usage.sqlite，防止重复使用预算"
            )
        db.commit()
        for attempt in range(6):
            if _balance_exhausted.is_set():
                raise RuntimeError("接口 HTTP 402，余额不足，本进程停止新请求")
            db.execute("BEGIN IMMEDIATE")
            spent = db.execute("SELECT COALESCE(SUM(amount),0) FROM usage").fetchone()[
                0
            ]
            ready = db.execute(
                "SELECT COALESCE(SUM(dialogues),0) FROM finalized"
            ).fetchone()[0]
            ceiling = 200 if item.startswith("V1") else 20
            if item.startswith("V2"):
                ceiling = 25 if ready < 1500 else 30
            if spent + reserve > ceiling:
                raise RuntimeError(
                    f"累计费用已到 {ceiling} 元预留边界，当前合格对话 {ready} 条"
                )
            instant = datetime.now(UTC)
            ticket = db.execute(
                "INSERT INTO usage(item,stage,model,state,amount,started) VALUES(?,?,?,'预留',?,?)",
                (item, stage, model, reserve, instant.isoformat()),
            ).lastrowid
            db.commit()
            start = time.monotonic()
            resp = _thread_http.session.post(
                url + "/chat/completions",
                headers={"Authorization": "Bearer " + key},
                json=body,
                timeout=(12, 150),
                allow_redirects=False,
            )
            try:
                error = resp.json().get("error") or {}
            except ValueError:
                error = {}
            if (
                resp.status_code == 429
                or isinstance(error, dict)
                and str(error.get("code")) == "1302"
            ):
                db.execute(
                    "UPDATE usage SET state='限流',amount=0 WHERE id=?", (ticket,)
                )
                db.commit()
                try:
                    delay = float(resp.headers.get("Retry-After", 0))
                except ValueError:
                    delay = 60
                time.sleep(max(2**attempt * 5, delay))
                continue
            if resp.status_code == 402:
                _balance_exhausted.set()
                db.execute(
                    "UPDATE usage SET state='余额拒绝402', amount=0 WHERE id=?",
                    (ticket,),
                )
                db.commit()
                raise RuntimeError("接口 HTTP 402，余额不足或当前请求预扣额度不足")
            if resp.status_code != 200:
                raise RuntimeError(f"接口 HTTP {resp.status_code}，保留预留金额")
            result = resp.json()
            usage = result["usage"]
            inp, out = usage["prompt_tokens"], usage["completion_tokens"]
            hit = usage.get(
                "prompt_cache_hit_tokens",
                usage.get("prompt_tokens_details", {}).get("cached_tokens", 0),
            )
            cost = ((inp - hit) * rates[0] + hit * rates[1] + out * rates[2]) / 1e6
            if item.startswith(("V1", "V2")):
                cost *= billing_factor(instant)
            msg = result["choices"][0]["message"]
            msg.pop("reasoning_content", None)
            db.execute(
                "UPDATE usage SET state='已返回', amount=?, tokens=?,seconds=? WHERE id=?",
                (cost, dump(usage), time.monotonic() - start, ticket),
            )
            db.commit()
            save(cache, msg)
            return msg
    raise RuntimeError("单路退避后仍限流，重跑本阶段续接")


if __name__ == "__main__":
    parse(__doc__)
    print("阶段目录", WORK, "；交付目录", PILOT)
