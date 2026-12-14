"""SQLite 存储：资产与锚点、带版本的知识图谱、作业与结论、依赖台账。

两条时间轴：
- 有效期（valid_from / valid_to）：这条知识在现实里何时生效、何时失效，来自文件的施行与废止日期。
- 图谱版本（added_in / removed_in）：我们的图谱何时加入、何时移除了它。任何历史版本都能原样查回。

节点和边从不原地修改：改 = 旧行标 removed_in，新行以新的 rev 加入。
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator, Literal, Protocol, Sequence

SCHEMA = """
CREATE TABLE IF NOT EXISTS assets (
    asset_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    title TEXT NOT NULL,
    issuer TEXT, doc_no TEXT,
    publish_date TEXT, effective_from TEXT, effective_to TEXT,
    status TEXT, source_url TEXT, sha256 TEXT, path TEXT,
    meta TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS anchors (
    anchor_id TEXT PRIMARY KEY,
    asset_id TEXT NOT NULL REFERENCES assets(asset_id),
    kind TEXT NOT NULL,
    locator TEXT NOT NULL DEFAULT '{}',
    text TEXT NOT NULL DEFAULT '',
    parent TEXT
);
CREATE INDEX IF NOT EXISTS anchors_asset ON anchors(asset_id);

CREATE TABLE IF NOT EXISTS nodes (
    node_id TEXT NOT NULL, rev INTEGER NOT NULL,
    type TEXT NOT NULL, label TEXT NOT NULL,
    props TEXT NOT NULL DEFAULT '{}',
    valid_from TEXT, valid_to TEXT,
    status TEXT NOT NULL DEFAULT 'candidate',
    origin TEXT NOT NULL DEFAULT 'rule',
    confidence REAL,
    added_in INTEGER NOT NULL, removed_in INTEGER,
    PRIMARY KEY (node_id, rev)
);
CREATE INDEX IF NOT EXISTS nodes_type ON nodes(type);
CREATE TABLE IF NOT EXISTS edges (
    edge_id TEXT NOT NULL, rev INTEGER NOT NULL,
    src TEXT NOT NULL, rel TEXT NOT NULL, dst TEXT NOT NULL,
    props TEXT NOT NULL DEFAULT '{}',
    valid_from TEXT, valid_to TEXT,
    status TEXT NOT NULL DEFAULT 'candidate',
    origin TEXT NOT NULL DEFAULT 'rule',
    confidence REAL,
    added_in INTEGER NOT NULL, removed_in INTEGER,
    PRIMARY KEY (edge_id, rev)
);
CREATE INDEX IF NOT EXISTS edges_src ON edges(src);
CREATE INDEX IF NOT EXISTS edges_dst ON edges(dst);
CREATE TABLE IF NOT EXISTS provenance (
    owner_id TEXT NOT NULL, anchor_id TEXT NOT NULL, quote TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (owner_id, anchor_id)
);

CREATE TABLE IF NOT EXISTS kg_versions (
    version INTEGER PRIMARY KEY,
    created_at REAL NOT NULL, author TEXT NOT NULL,
    summary TEXT NOT NULL, change_set_id TEXT
);
CREATE TABLE IF NOT EXISTS change_sets (
    change_set_id TEXT PRIMARY KEY,
    created_at REAL NOT NULL, source TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    summary TEXT NOT NULL DEFAULT '',
    ops TEXT NOT NULL DEFAULT '[]',
    review TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY, kind TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    context TEXT NOT NULL DEFAULT '{}',
    facts TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS conclusions (
    conclusion_id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL REFERENCES jobs(job_id),
    subject TEXT NOT NULL,
    status TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '{}',
    kg_version INTEGER NOT NULL,
    created_at REAL NOT NULL,
    superseded_by TEXT
);
CREATE INDEX IF NOT EXISTS conclusions_job ON conclusions(job_id);
CREATE TABLE IF NOT EXISTS ledger (
    conclusion_id TEXT NOT NULL REFERENCES conclusions(conclusion_id),
    dep_kind TEXT NOT NULL, dep_id TEXT NOT NULL, dep_rev INTEGER,
    PRIMARY KEY (conclusion_id, dep_kind, dep_id)
);
CREATE INDEX IF NOT EXISTS ledger_dep ON ledger(dep_kind, dep_id);
"""

# SQLite 的 REAL 是 8 字节；openGauss 中 REAL 是 4 字节，显式改成双精度以保持结果一致。
# insert_order 只属于远端实现，SQLite 保留原 DDL、rowid 顺序及已有文件的字节结构。
OPENGAUSS_SCHEMA = SCHEMA.replace(" REAL", " DOUBLE PRECISION").replace(
    "    parent TEXT\n);\nCREATE INDEX IF NOT EXISTS anchors_asset",
    "    parent TEXT, insert_order BIGSERIAL NOT NULL\n);\nCREATE INDEX IF NOT EXISTS anchors_asset",
).replace(" TEXT", ' TEXT COLLATE "C"')  # 与 SQLite 的 BINARY 一致，不受数据库默认语言排序影响

TABLES = ("assets", "anchors", "nodes", "edges", "provenance", "kg_versions", "change_sets",
          "jobs", "conclusions", "ledger")


class DatabaseBackend(Protocol):
    """Store 使用的最小 DB-API 兼容面，参数统一采用 SQLite 风格的 ``?``。"""

    def execute(self, sql: str, params: Sequence[Any] = ()) -> Any: ...

    def executemany(self, sql: str, params: Iterable[Sequence[Any]]) -> Any: ...

    def executescript(self, sql: str) -> Any: ...

    def commit(self) -> None: ...

    def rollback(self) -> None: ...

    def close(self) -> None: ...


_PRIMARY_KEYS = {
    "assets": {"asset_id"}, "anchors": {"anchor_id"}, "nodes": {"node_id", "rev"},
    "edges": {"edge_id", "rev"}, "provenance": {"owner_id", "anchor_id"},
    "kg_versions": {"version"}, "change_sets": {"change_set_id"}, "jobs": {"job_id"},
    "conclusions": {"conclusion_id"}, "ledger": {"conclusion_id", "dep_kind", "dep_id"},
    "vectors": {"node_id", "model"},
}


class OpenGaussBackend(DatabaseBackend):
    name: Literal["opengauss"] = "opengauss"

    def __init__(self, dsn: str, *, temporary: bool = False) -> None:
        try:
            import psycopg2
            from psycopg2.extras import DictCursor, execute_values
        except ImportError as exc:
            raise RuntimeError("openGauss 后端需要安装可选依赖：uv sync --extra opengauss") from exc
        self.dsn = dsn
        self.temporary = temporary
        self._dict_cursor = DictCursor
        self._execute_values = execute_values
        self.connection = psycopg2.connect(dsn)

    @staticmethod
    def _upsert(sql: str) -> str:
        """把本项目已有的 SQLite INSERT OR ... 改写成 openGauss UPSERT。"""
        m = re.match(
            r"\s*INSERT\s+OR\s+(REPLACE|IGNORE)\s+INTO\s+([A-Za-z_][A-Za-z0-9_]*)\s*"
            r"\(([^)]+)\)\s*VALUES\s*\(([^)]+)\)\s*$", sql, re.I | re.S,
        )
        if not m:
            return sql
        mode, table, raw_cols, values = m.groups()
        cols = [c.strip() for c in raw_cols.split(",")]
        base = f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({values})"
        if mode.upper() == "IGNORE":
            return base + " ON DUPLICATE KEY UPDATE NOTHING"
        keys = _PRIMARY_KEYS.get(table.lower(), set())
        updates = [c for c in cols if c.lower() not in keys]
        if table.lower() == "anchors" and "insert_order" not in updates:
            updates.append("insert_order")
        if not updates:
            return base + " ON DUPLICATE KEY UPDATE NOTHING"
        return base + " ON DUPLICATE KEY UPDATE " + ", ".join(f"{c} = EXCLUDED.{c}" for c in updates)

    def _sql(self, sql: str) -> str:
        return self._upsert(sql).replace("?", "%s")

    def execute(self, sql: str, params: Sequence[Any] = ()) -> Any:
        cursor = self.connection.cursor(cursor_factory=self._dict_cursor)
        cursor.execute(self._sql(sql), params)
        return cursor

    def executemany(self, sql: str, params: Iterable[Sequence[Any]]) -> Any:
        cursor = self.connection.cursor(cursor_factory=self._dict_cursor)
        cursor.executemany(self._sql(sql), params)
        return cursor

    def executescript(self, sql: str) -> None:
        if self.temporary:
            # openGauss 不支持 TEMP 表中的 SERIAL；仅测试/快照临时表退化为应用内编号。
            sql = sql.replace("CREATE TABLE IF NOT EXISTS", "CREATE TEMP TABLE").replace(
                "insert_order BIGSERIAL NOT NULL", "insert_order BIGINT NOT NULL")
        cursor = self.connection.cursor()
        try:
            for statement in sql.split(";"):
                if statement.strip():
                    cursor.execute(statement)
        finally:
            cursor.close()

    def commit(self) -> None:
        self.connection.commit()

    def rollback(self) -> None:
        self.connection.rollback()

    def close(self) -> None:
        self.connection.close()

    def insert_rows(self, table: str, columns: Sequence[str], rows: Sequence[Sequence[Any]]) -> None:
        cursor = self.connection.cursor()
        try:
            self._execute_values(cursor, f"INSERT INTO {table} ({', '.join(columns)}) VALUES %s", rows,
                                 page_size=500)
        finally:
            cursor.close()


@dataclass
class Node:
    node_id: str
    type: str
    label: str
    props: dict[str, Any] = field(default_factory=dict)
    valid_from: str | None = None
    valid_to: str | None = None
    status: str = "candidate"
    origin: str = "rule"
    confidence: float | None = None
    rev: int = 0
    added_in: int = 0
    removed_in: int | None = None


@dataclass
class Edge:
    src: str
    rel: str
    dst: str
    props: dict[str, Any] = field(default_factory=dict)
    valid_from: str | None = None
    valid_to: str | None = None
    status: str = "candidate"
    origin: str = "rule"
    confidence: float | None = None
    edge_id: str = ""
    rev: int = 0
    added_in: int = 0
    removed_in: int | None = None

    def __post_init__(self) -> None:
        if not self.edge_id:
            self.edge_id = f"{self.src}|{self.rel}|{self.dst}"


def _j(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True)


# 文件元数据里的行业范围标签是匹配用的简写（也是作业材料里“行业”字段的取值）；对外显示时换回原文措辞。
# GB 46768 第 1 章原文是“危险化学品生产、经营（带储存）企业”：不带储存的经营企业不在排除之列，不能简写成“危险化学品生产经营”。
SCOPE_TEXT = {"危险化学品生产经营": "危险化学品生产、经营（带储存）企业"}


def scope_text(labels: Iterable[str]) -> list[str]:
    return [SCOPE_TEXT.get(x, x) for x in labels]


def valid_on(valid_from: str | None, valid_to: str | None, date: str | None) -> bool:
    """date 当天这条知识是否有效。valid_to 是失效当日（当日起不再有效）。date 为空表示不按时间筛。"""
    if date is None:
        return True
    if valid_from and date < valid_from:
        return False
    if valid_to and date >= valid_to:
        return False
    return True


def configured_backend(backend: str | None = None) -> Literal["sqlite", "opengauss"]:
    name = (backend or os.environ.get("SHENRU_STORE") or "sqlite").strip().lower()
    if name == "sqlite":
        return "sqlite"
    if name == "opengauss":
        return "opengauss"
    raise ValueError(f"SHENRU_STORE 只支持 sqlite 或 opengauss，实际为 {name!r}")


class Store:
    def __init__(self, path: str | Path = ":memory:", *,
                 backend: Literal["sqlite", "opengauss"] | None = None,
                 dsn: str | None = None, temporary: bool | None = None) -> None:
        self.path = str(path)
        self.backend_name = configured_backend(backend)
        self.temporary = (self.path == ":memory:") if temporary is None else temporary
        if self.backend_name == "sqlite":
            conn = sqlite3.connect(self.path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            self.db: DatabaseBackend = conn
            schema = SCHEMA
        else:
            pg_dsn = dsn or os.environ.get("SHENRU_PG_DSN")
            if not pg_dsn:
                raise ValueError("SHENRU_STORE=opengauss 时必须设置 SHENRU_PG_DSN")
            self.db = OpenGaussBackend(pg_dsn, temporary=self.temporary)
            schema = OPENGAUSS_SCHEMA
        self.db.executescript(schema)
        self.db.commit()

    def close(self) -> None:
        self.db.close()

    def has_data(self) -> bool:
        """库中是否已有业务数据；用于构建命令的拒绝覆盖检查。"""
        return any(self.db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is not None for table in TABLES)

    @contextmanager
    def tx(self) -> Iterator[DatabaseBackend]:
        try:
            yield self.db
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise

    # ---------- 资产与锚点 ----------
    def put_asset(self, asset_id: str, kind: str, title: str, **kw: Any) -> None:
        meta = kw.pop("meta", {})
        cols = ["issuer", "doc_no", "publish_date", "effective_from", "effective_to",
                "status", "source_url", "sha256", "path"]
        unknown = set(kw) - set(cols)
        if unknown:
            raise TypeError(f"未知资产字段: {sorted(unknown)}")
        vals = [kw.get(c) for c in cols]
        self.db.execute(
            f"INSERT OR REPLACE INTO assets (asset_id, kind, title, {', '.join(cols)}, meta, created_at) "
            f"VALUES (?, ?, ?, {', '.join('?' * len(cols))}, ?, ?)",
            [asset_id, kind, title, *vals, _j(meta), time.time()],
        )

    def get_asset(self, asset_id: str) -> dict[str, Any] | None:
        r = self.db.execute("SELECT * FROM assets WHERE asset_id = ?", [asset_id]).fetchone()
        if not r:
            return None
        d = dict(r)
        d["meta"] = json.loads(d["meta"])
        return d

    def put_anchor(self, anchor_id: str, asset_id: str, kind: str, text: str = "",
                   locator: dict[str, Any] | None = None, parent: str | None = None) -> None:
        cols = "anchor_id, asset_id, kind, locator, text, parent"
        args = [anchor_id, asset_id, kind, _j(locator or {}), text, parent]
        if self.backend_name == "opengauss" and self.temporary:
            # openGauss 临时表不能使用 SERIAL。此连接独占该表。
            cols += ", insert_order"
            args.append(self.db.execute("SELECT COALESCE(MAX(insert_order), 0) + 1 FROM anchors").fetchone()[0])
        marks = ",".join("?" for _ in args)
        self.db.execute(f"INSERT OR REPLACE INTO anchors ({cols}) VALUES ({marks})", args)

    def get_anchor(self, anchor_id: str) -> dict[str, Any] | None:
        r = self.db.execute("SELECT anchor_id, asset_id, kind, locator, text, parent FROM anchors WHERE anchor_id = ?",
                            [anchor_id]).fetchone()
        if not r:
            return None
        d = dict(r)
        d["locator"] = json.loads(d["locator"])
        return d

    def anchors_of(self, asset_id: str) -> list[dict[str, Any]]:
        order = "insert_order" if self.backend_name == "opengauss" else "rowid"
        rows = self.db.execute("SELECT anchor_id, asset_id, kind, locator, text, parent FROM anchors"
                               f" WHERE asset_id = ? ORDER BY {order}", [asset_id]).fetchall()
        return [dict(r) | {"locator": json.loads(r["locator"])} for r in rows]

    # ---------- 图谱版本 ----------
    def current_version(self) -> int:
        r = self.db.execute("SELECT MAX(version) AS v FROM kg_versions").fetchone()
        return r["v"] or 0

    def new_version(self, author: str, summary: str, change_set_id: str | None = None) -> int:
        if self.backend_name == "opengauss":
            self.db.execute("LOCK TABLE kg_versions IN EXCLUSIVE MODE")
        v = self.current_version() + 1
        self.db.execute(
            "INSERT INTO kg_versions (version, created_at, author, summary, change_set_id) VALUES (?,?,?,?,?)",
            [v, time.time(), author, summary, change_set_id],
        )
        return v

    def versions(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.execute("SELECT * FROM kg_versions ORDER BY version")]

    # ---------- 节点 ----------
    @staticmethod
    def _node(r: Any) -> Node:
        return Node(r["node_id"], r["type"], r["label"], json.loads(r["props"]), r["valid_from"], r["valid_to"],
                    r["status"], r["origin"], r["confidence"], r["rev"], r["added_in"], r["removed_in"])

    @staticmethod
    def _at(version: int | None) -> tuple[str, list[Any]]:
        if version is None:
            return "removed_in IS NULL", []
        return "added_in <= ? AND (removed_in IS NULL OR removed_in > ?)", [version, version]

    def get_node(self, node_id: str, version: int | None = None) -> Node | None:
        cond, args = self._at(version)
        r = self.db.execute(f"SELECT * FROM nodes WHERE node_id = ? AND {cond}", [node_id, *args]).fetchone()
        return self._node(r) if r else None

    def nodes(self, type: str | None = None, version: int | None = None,
              status: str | None = None, on_date: str | None = None) -> list[Node]:
        cond, args = self._at(version)
        sql = f"SELECT * FROM nodes WHERE {cond}"
        if type:
            sql += " AND type = ?"
            args.append(type)
        if status:
            sql += " AND status = ?"
            args.append(status)
        out = [self._node(r) for r in self.db.execute(sql + " ORDER BY node_id", args)]
        return [n for n in out if valid_on(n.valid_from, n.valid_to, on_date)]

    def upsert_node(self, node: Node, version: int) -> Node:
        """写入节点。内容与当前版本相同则不动；不同则旧行封存、新行加入。"""
        cur = self.get_node(node.node_id)
        if cur and (cur.type, cur.label, cur.props, cur.valid_from, cur.valid_to, cur.status, cur.origin,
                    cur.confidence) == (node.type, node.label, node.props, node.valid_from, node.valid_to,
                                        node.status, node.origin, node.confidence):
            return cur
        rev = 0
        if cur:
            self.db.execute("UPDATE nodes SET removed_in = ? WHERE node_id = ? AND rev = ?",
                            [version, cur.node_id, cur.rev])
            rev = cur.rev + 1
        self.db.execute(
            "INSERT INTO nodes (node_id, rev, type, label, props, valid_from, valid_to, status, origin, confidence, added_in)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [node.node_id, rev, node.type, node.label, _j(node.props), node.valid_from, node.valid_to,
             node.status, node.origin, node.confidence, version],
        )
        node.rev, node.added_in, node.removed_in = rev, version, None
        return node

    def remove_node(self, node_id: str, version: int) -> None:
        self.db.execute("UPDATE nodes SET removed_in = ? WHERE node_id = ? AND removed_in IS NULL", [version, node_id])
        self.db.execute("UPDATE edges SET removed_in = ? WHERE (src = ? OR dst = ?) AND removed_in IS NULL",
                        [version, node_id, node_id])

    # ---------- 边 ----------
    @staticmethod
    def _edge(r: Any) -> Edge:
        return Edge(r["src"], r["rel"], r["dst"], json.loads(r["props"]), r["valid_from"], r["valid_to"],
                    r["status"], r["origin"], r["confidence"], r["edge_id"], r["rev"], r["added_in"], r["removed_in"])

    def get_edge(self, edge_id: str, version: int | None = None) -> Edge | None:
        cond, args = self._at(version)
        r = self.db.execute(f"SELECT * FROM edges WHERE edge_id = ? AND {cond}", [edge_id, *args]).fetchone()
        return self._edge(r) if r else None

    def edges(self, src: str | None = None, rel: str | None = None, dst: str | None = None,
              version: int | None = None, on_date: str | None = None) -> list[Edge]:
        cond, args = self._at(version)
        sql = f"SELECT * FROM edges WHERE {cond}"
        for col, val in (("src", src), ("rel", rel), ("dst", dst)):
            if val is not None:
                sql += f" AND {col} = ?"
                args.append(val)
        out = [self._edge(r) for r in self.db.execute(sql + " ORDER BY edge_id", args)]
        return [e for e in out if valid_on(e.valid_from, e.valid_to, on_date)]

    def upsert_edge(self, edge: Edge, version: int) -> Edge:
        cur = self.get_edge(edge.edge_id)
        if cur and (cur.props, cur.valid_from, cur.valid_to, cur.status, cur.origin, cur.confidence) == (
                edge.props, edge.valid_from, edge.valid_to, edge.status, edge.origin, edge.confidence):
            return cur
        rev = 0
        if cur:
            self.db.execute("UPDATE edges SET removed_in = ? WHERE edge_id = ? AND rev = ?",
                            [version, cur.edge_id, cur.rev])
            rev = cur.rev + 1
        self.db.execute(
            "INSERT INTO edges (edge_id, rev, src, rel, dst, props, valid_from, valid_to, status, origin, confidence, added_in)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            [edge.edge_id, rev, edge.src, edge.rel, edge.dst, _j(edge.props), edge.valid_from, edge.valid_to,
             edge.status, edge.origin, edge.confidence, version],
        )
        edge.rev, edge.added_in, edge.removed_in = rev, version, None
        return edge

    def remove_edge(self, edge_id: str, version: int) -> None:
        self.db.execute("UPDATE edges SET removed_in = ? WHERE edge_id = ? AND removed_in IS NULL", [version, edge_id])

    # ---------- 出处 ----------
    def add_provenance(self, owner_id: str, anchor_id: str, quote: str = "") -> None:
        self.db.execute("INSERT OR REPLACE INTO provenance (owner_id, anchor_id, quote) VALUES (?,?,?)",
                        [owner_id, anchor_id, quote])

    def provenance(self, owner_id: str) -> list[dict[str, Any]]:
        return [dict(r) for r in self.db.execute(
            "SELECT p.anchor_id, p.quote, a.asset_id, a.text FROM provenance p LEFT JOIN anchors a USING (anchor_id)"
            " WHERE p.owner_id = ? ORDER BY p.anchor_id", [owner_id])]

    # ---------- 版本差异 ----------
    def diff(self, v_from: int, v_to: int) -> dict[str, list[str]]:
        """两个图谱版本之间新增、移除、修改了哪些节点和边（按 id）。"""
        out: dict[str, list[str]] = {}
        for table, key in (("nodes", "node_id"), ("edges", "edge_id")):
            added = {r[0] for r in self.db.execute(
                f"SELECT {key} FROM {table} WHERE added_in > ? AND added_in <= ?", [v_from, v_to])}
            removed = {r[0] for r in self.db.execute(
                f"SELECT {key} FROM {table} WHERE removed_in > ? AND removed_in <= ?", [v_from, v_to])}
            out[f"{table}_modified"] = sorted(added & removed)
            out[f"{table}_added"] = sorted(added - removed)
            out[f"{table}_removed"] = sorted(removed - added)
        return out

    # ---------- 变更集 ----------
    def put_change_set(self, change_set_id: str, source: str, summary: str, ops: list[dict[str, Any]],
                       status: str = "pending") -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO change_sets (change_set_id, created_at, source, status, summary, ops) VALUES (?,?,?,?,?,?)",
            [change_set_id, time.time(), source, status, summary, _j(ops)],
        )

    def get_change_set(self, change_set_id: str) -> dict[str, Any] | None:
        r = self.db.execute("SELECT * FROM change_sets WHERE change_set_id = ?", [change_set_id]).fetchone()
        if not r:
            return None
        d = dict(r)
        d["ops"] = json.loads(d["ops"])
        d["review"] = json.loads(d["review"])
        return d

    def set_change_set_status(self, change_set_id: str, status: str, review: dict[str, Any] | None = None) -> None:
        self.db.execute("UPDATE change_sets SET status = ?, review = ? WHERE change_set_id = ?",
                        [status, _j(review or {}), change_set_id])

    # ---------- 作业、结论、台账 ----------
    def put_job(self, job_id: str, kind: str, title: str, context: dict[str, Any], facts: dict[str, Any]) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO jobs (job_id, kind, title, context, facts, created_at) VALUES (?,?,?,?,?,?)",
            [job_id, kind, title, _j(context), _j(facts), time.time()],
        )

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        r = self.db.execute("SELECT * FROM jobs WHERE job_id = ?", [job_id]).fetchone()
        if not r:
            return None
        d = dict(r)
        d["context"] = json.loads(d["context"])
        d["facts"] = json.loads(d["facts"])
        return d

    def jobs(self, kind: str | None = None) -> list[dict[str, Any]]:
        sql, args = "SELECT job_id FROM jobs", []
        if kind:
            sql += " WHERE kind = ?"
            args.append(kind)
        return [self.get_job(r[0]) for r in self.db.execute(sql + " ORDER BY job_id", args)]  # type: ignore[misc]

    def put_conclusion(self, conclusion_id: str, job_id: str, subject: str, status: str, detail: dict[str, Any],
                       deps: Iterable[tuple[str, str, int | None]], kg_version: int) -> None:
        """写入结论及其依赖。同一 (job, subject) 的旧结论标为被替代。"""
        self.db.execute(
            "UPDATE conclusions SET superseded_by = ? WHERE job_id = ? AND subject = ? AND superseded_by IS NULL"
            " AND conclusion_id != ?", [conclusion_id, job_id, subject, conclusion_id])
        self.db.execute(
            "INSERT OR REPLACE INTO conclusions (conclusion_id, job_id, subject, status, detail, kg_version, created_at)"
            " VALUES (?,?,?,?,?,?,?)",
            [conclusion_id, job_id, subject, status, _j(detail), kg_version, time.time()],
        )
        self.db.execute("DELETE FROM ledger WHERE conclusion_id = ?", [conclusion_id])
        self.db.executemany(
            "INSERT OR IGNORE INTO ledger (conclusion_id, dep_kind, dep_id, dep_rev) VALUES (?,?,?,?)",
            [(conclusion_id, k, i, r) for k, i, r in deps],
        )

    def conclusions(self, job_id: str | None = None, current_only: bool = True) -> list[dict[str, Any]]:
        sql, args = "SELECT * FROM conclusions WHERE 1=1", []
        if job_id:
            sql += " AND job_id = ?"
            args.append(job_id)
        if current_only:
            sql += " AND superseded_by IS NULL"
        return [dict(r) | {"detail": json.loads(r["detail"])} for r in self.db.execute(sql + " ORDER BY conclusion_id", args)]

    def deps_of(self, conclusion_id: str) -> list[tuple[str, str, int | None]]:
        return [(r["dep_kind"], r["dep_id"], r["dep_rev"]) for r in self.db.execute(
            "SELECT dep_kind, dep_id, dep_rev FROM ledger WHERE conclusion_id = ? ORDER BY dep_kind, dep_id",
            [conclusion_id])]

    def conclusions_depending_on(self, dep_kind: str, dep_ids: Iterable[str]) -> list[str]:
        ids = list(dep_ids)
        if not ids:
            return []
        q = ",".join("?" * len(ids))
        return [r[0] for r in self.db.execute(
            f"SELECT DISTINCT l.conclusion_id FROM ledger l JOIN conclusions c USING (conclusion_id)"
            f" WHERE l.dep_kind = ? AND l.dep_id IN ({q}) AND c.superseded_by IS NULL ORDER BY 1", [dep_kind, *ids])]

    def clone(self) -> Store:
        """复制为隔离 Store；openGauss 副本位于独立会话的 TEMP 表。"""
        if self.backend_name == "sqlite":
            other = Store(backend="sqlite")
            assert isinstance(self.db, sqlite3.Connection) and isinstance(other.db, sqlite3.Connection)
            self.db.backup(other.db)
            return other
        assert isinstance(self.db, OpenGaussBackend)
        # 一条 SELECT 取得同一 MVCC 快照；逐表 SELECT 在 READ COMMITTED 下可能跨越并发提交。
        union = " UNION ALL ".join(
            f"SELECT '{table}' AS table_name, row_to_json(record_row)::TEXT AS payload FROM {table} record_row"
            for table in TABLES)
        buckets: dict[str, list[dict[str, Any]]] = {table: [] for table in TABLES}
        for row in self.db.execute(union):
            buckets[row["table_name"]].append(json.loads(row["payload"]))
        other: Store | None = None
        try:
            other = Store(backend="opengauss", dsn=self.db.dsn, temporary=True)
            assert isinstance(other.db, OpenGaussBackend)
            for table in TABLES:
                rows = buckets[table]
                if not rows:
                    continue
                cols = list(rows[0])
                other.db.insert_rows(table, cols, [[row[col] for col in cols] for row in rows])
            other.db.commit()
            return other
        except Exception:
            if other is not None:
                other.close()
            raise

    def related_nodes(self, start_id: str, max_hops: int = 3, *, version: int | None = None,
                      on_date: str | None = None, rels: Iterable[str] | None = None) -> list[dict[str, Any]]:
        """沿双向关系找 N 跳内节点，每个节点只返回最短深度。"""
        if not isinstance(max_hops, int) or max_hops < 0:
            raise ValueError("max_hops 必须是非负整数")
        if max_hops == 0:
            return []
        rel_filter = tuple(sorted(set(rels or ())))
        if rels is not None and not rel_filter:
            return []
        start = self.get_node(start_id, version)
        if start is None or not valid_on(start.valid_from, start.valid_to, on_date):
            return []
        if self.backend_name == "opengauss":
            edge_at, edge_args = self._qualified_at("e", version)
            step_at, step_args = self._qualified_at("step", version)
            node_at, node_args = self._qualified_at("n", version)
            rel_sql, rel_args = "", []
            if rel_filter:
                rel_sql = " AND e.rel IN (" + ",".join("?" * len(rel_filter)) + ")"
                rel_args.extend(rel_filter)
            edge_date = step_date = node_date = ""
            edge_date_args: list[Any] = []
            step_date_args: list[Any] = []
            node_date_args: list[Any] = []
            if on_date is not None:
                edge_date = " AND (e.valid_from IS NULL OR e.valid_from = '' OR e.valid_from <= ?)" \
                            " AND (e.valid_to IS NULL OR e.valid_to = '' OR e.valid_to > ?)"
                step_date = " AND (step.valid_from IS NULL OR step.valid_from = '' OR step.valid_from <= ?)" \
                            " AND (step.valid_to IS NULL OR step.valid_to = '' OR step.valid_to > ?)"
                node_date = " AND (n.valid_from IS NULL OR n.valid_from = '' OR n.valid_from <= ?)" \
                            " AND (n.valid_to IS NULL OR n.valid_to = '' OR n.valid_to > ?)"
                edge_date_args = step_date_args = node_date_args = [on_date, on_date]
            sql = f"""
                WITH RECURSIVE walk(node_id, depth) AS (
                    SELECT CAST(? AS TEXT) COLLATE "C", 0
                    UNION
                    SELECT CASE WHEN e.src = w.node_id THEN e.dst ELSE e.src END, w.depth + 1
                    FROM walk w JOIN edges e ON (e.src = w.node_id OR e.dst = w.node_id)
                    JOIN nodes step ON step.node_id = CASE WHEN e.src = w.node_id THEN e.dst ELSE e.src END
                    WHERE w.depth < ? AND {edge_at}{edge_date}{rel_sql} AND {step_at}{step_date}
                ), nearest AS (
                    SELECT node_id, MIN(depth) AS depth FROM walk GROUP BY node_id
                )
                SELECT n.*, nearest.depth FROM nearest JOIN nodes n ON n.node_id = nearest.node_id
                WHERE nearest.depth > 0 AND {node_at}{node_date}
                ORDER BY nearest.depth, n.node_id
            """
            args = [start_id, max_hops, *edge_args, *edge_date_args, *rel_args,
                    *step_args, *step_date_args, *node_args, *node_date_args]
            rows = self.db.execute(sql, args).fetchall()
            depths = {r["node_id"]: int(r["depth"]) for r in rows}
            nodes = {r["node_id"]: self._node(r) for r in rows}
        else:
            depths = self._python_depths(start_id, max_hops, version, on_date, rel_filter)
            nodes = {nid: n for nid in depths if (n := self.get_node(nid, version)) is not None}
        out: list[dict[str, Any]] = []
        for node_id, depth in sorted(depths.items(), key=lambda item: (item[1], item[0])):
            n = nodes[node_id]
            out.append({"node_id": n.node_id, "type": n.type, "label": n.label, "depth": depth})
        return out

    @staticmethod
    def _qualified_at(alias: str, version: int | None) -> tuple[str, list[Any]]:
        if version is None:
            return f"{alias}.removed_in IS NULL", []
        return (f"{alias}.added_in <= ? AND ({alias}.removed_in IS NULL OR {alias}.removed_in > ?)",
                [version, version])

    def _python_depths(self, start_id: str, max_hops: int, version: int | None, on_date: str | None,
                       rel_filter: tuple[str, ...]) -> dict[str, int]:
        adjacency: dict[str, set[str]] = {}
        valid_nodes = {node.node_id for node in self.nodes(version=version, on_date=on_date)}
        for edge in self.edges(version=version, on_date=on_date):
            if (rel_filter and edge.rel not in rel_filter) or edge.src not in valid_nodes or edge.dst not in valid_nodes:
                continue
            adjacency.setdefault(edge.src, set()).add(edge.dst)
            adjacency.setdefault(edge.dst, set()).add(edge.src)
        depths = {start_id: 0}
        frontier = [start_id]
        for depth in range(1, max_hops + 1):
            next_frontier = sorted({dst for src in frontier for dst in adjacency.get(src, ()) if dst not in depths})
            for node_id in next_frontier:
                depths[node_id] = depth
            frontier = next_frontier
            if not frontier:
                break
        depths.pop(start_id, None)
        return depths
