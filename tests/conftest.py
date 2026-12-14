import os
from pathlib import Path
from uuid import uuid4

import pytest
import yaml

from shenru.assets.normparse import normalize_pdf_text
from shenru.onto.load import ingest_gb_text, load_obligations
from shenru.store import Store

ROOT = Path(__file__).parent.parent
SEED = ROOT / "data/seed"


def isolate_demo_database(request):
    """每份演示需要能重新连接的空库。SQLite 用 tmp_path，openGauss 用独立模式。"""
    if os.environ.get("SHENRU_STORE", "sqlite").lower() != "opengauss":
        return
    import psycopg2
    from psycopg2.extensions import make_dsn, parse_dsn

    dsn = os.environ["SHENRU_PG_DSN"]
    schema = "test_shenru_" + uuid4().hex
    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(f"CREATE SCHEMA {schema}")
    env = pytest.MonkeyPatch()

    def cleanup():
        env.undo()
        try:
            with conn.cursor() as cur:
                cur.execute(f"DROP SCHEMA {schema} CASCADE")
        finally:
            conn.close()

    request.addfinalizer(cleanup)
    options = parse_dsn(dsn).get("options", "")
    env.setenv("SHENRU_PG_DSN", make_dsn(dsn, options=f"{options} -c search_path={schema}".strip()))


def graph_snapshot(store):
    """比较演示库中每张表的全部行，包括旧修订和依赖台账。"""
    if store.backend_name == "sqlite":
        return list(store.db.iterdump())
    tables = store.db.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname=current_schema() ORDER BY tablename"
    ).fetchall()
    assert {"nodes", "ledger"} <= {t[0] for t in tables}
    return {t[0]: sorted(tuple(r) for r in store.db.execute(f'SELECT * FROM "{t[0]}"'))
            for t in tables}


def load_job(store: Store, name: str = "sewage-ok", job_id: str | None = None, mutate=None) -> str:
    j = yaml.safe_load((SEED / f"sample_jobs/{name}.yaml").read_text(encoding="utf-8"))
    if mutate:
        mutate(j["facts"])
    jid = job_id or j["job_id"]
    store.put_job(jid, j["kind"], j["title"], {}, j["facts"])
    store.db.commit()
    return jid


@pytest.fixture()
def kg() -> Store:
    s = Store()
    v = s.new_version("seed", "装入 GB 46768—2025")
    text = normalize_pdf_text((SEED / "gb46768-2025.pdftext.txt").read_text(encoding="utf-8"), running_head="GB46768—2025")
    ingest_gb_text(s, v, "GB46768-2025", "GB 46768—2025 有限空间作业安全技术规范", text,
                   effective_from="2026-05-01", doc_no="GB 46768—2025")
    load_obligations(s, v, SEED / "obligations.gb46768.yaml")
    s.db.commit()
    return s


@pytest.fixture()
def full() -> Store:
    """按文件登记表完整构建的图谱（国标 + 13 号令 + 59 号令 + 安全生产法）。"""
    from shenru.build import build
    s = Store()
    build(s, SEED, ROOT / "tests/_no_raw")      # 测试只用入库的种子，不依赖本机的原始资料
    return s
