"""用 python -m shenru.web 启动查看端。"""
import argparse
from pathlib import Path

import uvicorn

from ..api import Service
from ..store import Store, configured_backend
from .app import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="慎入 · 离线证据查看端")
    parser.add_argument("--db", default="data/shenru.db", help="已有数据库路径")
    parser.add_argument("--port", type=int, default=8900, help="监听端口")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址")
    args = parser.parse_args()
    if configured_backend() == "sqlite" and not Path(args.db).is_file():
        parser.error("数据库不存在，请先通过 python -m shenru.web.demo --db <路径> 创建演示库")
    store = Store(args.db)
    if store.backend_name == "opengauss" and not store.has_data():
        store.close()
        parser.error("SHENRU_PG_DSN 指向的 openGauss schema 为空，请先构建图谱")
    try:
        uvicorn.run(create_app(Service(store)), host=args.host, port=args.port)
    finally:
        store.close()


if __name__ == "__main__":
    main()
