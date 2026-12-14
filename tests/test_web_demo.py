from pathlib import Path

import pytest
from conftest import graph_snapshot, isolate_demo_database

from shenru.api import Service
from shenru.store import Store
from shenru.web.demo import create_demo


def test_demo_builds_jobs_with_resolvable_material_and_pending_feedback(tmp_path: Path, request):
    isolate_demo_database(request)
    db = tmp_path / "demo.db"
    create_demo(db)
    store = Store(db)
    try:
        api = Service(store)
        jobs = store.jobs()
        assert len(jobs) == 4
        assert len(api.pending_changes()["待确认"]) == 1
        assert store.conclusions("DEMO-SEWAGE-OK")
        assert api.job_check("DEMO-SEWAGE-OK")["结论"] == "可作业"
        report = api.job_check("DEMO-SEWAGE-GAS", detail="all")
        assert report["结论"] == "不得作业"
        anchors = [anchor for row in report["明细"] for anchor in row.get("材料位置", [])]
        assert anchors
        assert all("原文" in api.cite(anchor) and api.cite(anchor)["原文"] for anchor in anchors)
        preview = api.update_preview(api.pending_changes()["待确认"][0]["change_set_id"])
        assert preview["将要重算"]
        before = db.read_bytes() if store.backend_name == "sqlite" else graph_snapshot(store)
    finally:
        store.db.close()
    with pytest.raises(SystemExit, match="拒绝覆盖"):
        create_demo(db)
    if store.backend_name == "sqlite":
        assert db.read_bytes() == before
    else:
        assert not db.exists()
        reopened = Store(db)
        try:
            assert graph_snapshot(reopened) == before
        finally:
            reopened.close()
