"""生成用于本地网页演示的人工构造数据（并非真实作业记录）。"""
from __future__ import annotations

import argparse
from copy import deepcopy
from pathlib import Path
from typing import Any

import yaml

from shenru.api import Service
from shenru.build import build
from shenru.store import Store, configured_backend
from shenru.web.labels import anchor_spot, show

ROOT = Path(__file__).resolve().parents[2]


def _register_anchors(store: Store, job_id: str, value: Any) -> None:
    """为样例中带位置的字段登记可查看的演示材料原文。"""
    if isinstance(value, dict):
        if "v" in value and "a" in value:
            old = value["a"]
            asset_suffix, fragment = old.split("#", 1)
            material = asset_suffix.rsplit(".", 1)[-1]
            asset_id = f"{job_id}.{material}"
            anchor_id = f"{asset_id}#{fragment}"
            value["a"] = anchor_id
            spot = anchor_spot(anchor_id) or {"材料": material, "位置": fragment}
            store.put_asset(asset_id, "作业材料", f"{spot['材料']}（{job_id}，人工构造的演示材料）", status="演示")
            store.put_anchor(anchor_id, asset_id, "field", f"{spot['位置']}：{show(value['v'])}",
                             locator={"label": spot["位置"]})
        else:
            for child in value.values():
                _register_anchors(store, job_id, child)
    elif isinstance(value, list):
        for child in value:
            _register_anchors(store, job_id, child)


def create_demo(db: Path, raw: Path | None = None) -> None:
    """新建演示数据库；已有路径永不覆盖。raw 是原始资料目录（处罚案例、事故报告），不给就只用仓库里的种子。"""
    if configured_backend() == "sqlite":
        db.parent.mkdir(parents=True, exist_ok=True)
        try:
            with db.open("xb"):
                pass
        except FileExistsError:
            raise SystemExit(f"{db} 已存在，拒绝覆盖；请指定新路径。")
    store = Store(db)
    if store.backend_name == "opengauss" and store.has_data():
        store.close()
        raise SystemExit("SHENRU_PG_DSN 指向的 openGauss schema 已有数据，拒绝覆盖；请换用空 schema。")
    try:
        build(store, ROOT / "data/seed", raw or ROOT / "tests/_no_raw", author="演示构建")
        sample = yaml.safe_load((ROOT / "data/seed/sample_jobs/sewage-ok.yaml").read_text(encoding="utf-8"))
        api = Service(store)
        variants = [("DEMO-SEWAGE-OK", "正常作业", None),
                    ("DEMO-SEWAGE-GAS", "硫化氢超限", "gas"),
                    ("DEMO-SEWAGE-BRIEF", "缺少安全交底", "brief"),
                    ("DEMO-SEWAGE-CONFLICT", "材料名称不一致", "conflict")]
        for job_id, description, problem in variants:
            facts = deepcopy(sample["facts"])
            if problem == "gas":
                facts["gas"]["recheck"][2]["H2S"] = {"v": 12, "a": f"{job_id}.gas#recheck.3.H2S"}
            elif problem == "brief":
                del facts["briefing"]
            elif problem == "conflict":
                facts["permit"]["space_name"]["v"] = "2号厌氧池"
            _register_anchors(store, job_id, facts)
            api.job_submit(job_id, f"{sample['title']}（{description}）", facts, sample["kind"])
            api.job_check(job_id)
        result = api.feedback_submit("TH.GB46768-2025.gas_alarm_ppm.硫化氢", {"props": {"value": 1}},
                                     by="演示安全员", note="演示反馈：假设收紧硫化氢限值，需人工确认")
        if "错误" in result:
            raise RuntimeError(result["错误"])
        store.db.commit()
    finally:
        store.db.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="新建慎入网页演示数据库（人工构造数据）")
    parser.add_argument("--db", required=True, help="新数据库路径；已有文件不会覆盖")
    parser.add_argument("--raw", default=str(ROOT / "data/raw"), help="原始资料目录（有处罚案例和事故报告时一并装入）")
    args = parser.parse_args()
    create_demo(Path(args.db), Path(args.raw))
    print(f"演示数据库已创建：{args.db}")
    from ..embed import prebuild
    from ..store import Store
    store = Store(Path(args.db))
    n = prebuild(store)
    store.close()
    print("向量检索不可用（未安装 embed 依赖或本机没有向量模型），未预算向量表" if n is None else f"向量表已就绪：{n} 条")


if __name__ == "__main__":
    main()
