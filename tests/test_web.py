"""查看端路由与人工操作的行为测试。"""
from urllib.parse import quote
import re

import pytest
from conftest import graph_snapshot as snapshot, isolate_demo_database
from starlette.testclient import TestClient

from shenru.api import Service
from shenru.store import Edge, Node, Store
from shenru.web.app import create_app
from shenru.web.demo import create_demo


@pytest.fixture
def web(tmp_path, request):
    isolate_demo_database(request)
    path = tmp_path / "demo.db"
    create_demo(path)
    store = Store(path)
    api = Service(store)
    client = TestClient(create_app(api))
    yield client, api, store
    client.close()
    store.db.close()


def test_routes_and_offline_resources(web):
    client, api, store = web
    change = api.pending_changes()["待确认"][0]["change_set_id"]
    paths = {
        "/": "DEMO-SEWAGE-OK",
        "/job/DEMO-SEWAGE-GAS": "不得作业",
        "/kg?q=硫化氢": "硫化氢",
        "/kg/node/" + quote("GB46768-2025#6.3.1", safe=""): "监护",
        "/changes": "待确认",
        "/changes/" + change: "将要重算",
        "/versions": "图谱版本",
        "/versions/0/1": "新增节点",
        "/assets": "资料",
        "/asset/DEMO-SEWAGE-GAS.gas": "recheck.3.H2S",
        "/violation": "这是认定建议",
        "/review": "待确认",
    }
    for path, expected in paths.items():
        response = client.get(path)
        assert response.status_code == 200, path
        assert expected in response.text, path
        assert not re.search(r'''(?:src|href)\s*=\s*["']https?://''', response.text, re.I), path
    report = client.get("/job/DEMO-SEWAGE-GAS").text
    assert "条款原文" in report and "材料位置" in report
    assert store.get_anchor("GB46768-2025#5.9.1")["text"] in report
    assert "/asset/DEMO-SEWAGE-GAS.gas#" in report
    preview = api.update_preview(change)
    assert f"{len(preview['将要重算'])} 条" in client.get("/changes/" + change).text
    result = client.post("/violation", data={"facts": "作业前未进行气体检测", "date": "2026-06-03", "industry": "轻工"})
    assert result.status_code == 200 and "当时有效且适用的文件" in result.text
    assert "违反的条款原文" in result.text
    assert not re.search(r'''(?:src|href)\s*=\s*["']https?://''', result.text, re.I)


def test_preview_and_report_are_read_only_and_confirm_records_history(web):
    client, api, store = web
    change = api.pending_changes()["待确认"][0]["change_set_id"]
    before = snapshot(store)
    assert client.get("/changes/" + change).status_code == 200
    assert client.get("/job/DEMO-SEWAGE-OK").status_code == 200
    assert snapshot(store) == before
    assert client.post("/changes/" + change, data={"action": "apply", "reviewer": " "}).status_code == 400
    assert snapshot(store) == before
    version = store.current_version()
    response = client.post("/changes/" + change, data={"action": "apply", "reviewer": "安全主管"}, follow_redirects=False)
    assert response.status_code == 303
    assert store.current_version() == version + 1
    history = client.get("/job/DEMO-SEWAGE-OK").text
    assert "结论历史" in history and f"图谱第 {version} 版" in history and f"图谱第 {version + 1} 版" in history
    assert "安全主管" in client.get("/changes/" + change).text
    diff = client.get(f"/versions/{version}/{version + 1}")
    assert diff.status_code == 200 and "修改节点" in diff.text and "硫化氢" in diff.text
    assert client.post("/changes/" + change, data={"action": "apply", "reviewer": "安全主管"}).status_code == 409


def test_reject_change_cannot_be_repeated(web):
    client, api, store = web
    change = api.pending_changes()["待确认"][0]["change_set_id"]
    version = store.current_version()
    response = client.post("/changes/" + change, data={"action": "reject", "reviewer": "张三", "reason": "演示"}, follow_redirects=False)
    assert response.status_code == 303 and store.current_version() == version
    assert "张三" in client.get("/changes/" + change).text
    assert client.post("/changes/" + change, data={"action": "reject", "reviewer": "张三"}).status_code == 409


def test_review_candidates_and_encoded_nodes(web):
    client, api, store = web
    version = store.current_version()
    a = Node("TEST.中文#节点@1", "Term", "待确认测试节点", status="candidate", confidence=0.8)
    b = Node("TEST.中文#节点@2", "Term", "待驳回测试节点", status="candidate")
    c = Node("TEST.中文#节点@3", "Term", "第二个待驳回节点", status="candidate")
    for node in (a, b, c):
        store.upsert_node(node, version)
    edge = Edge(a.node_id, "about", b.node_id, status="candidate", confidence=0.7)
    other = Edge(b.node_id, "about", c.node_id, status="candidate")
    for item in (edge, other):
        store.upsert_edge(item, version)
    store.db.commit()
    node_page = client.get("/kg/node/" + quote(a.node_id, safe=""))
    assert node_page.status_code == 200 and "待确认测试节点" in node_page.text
    assert "待确认测试节点" in client.get("/review").text
    assert client.post("/review", data={"selection": "node:" + a.node_id, "action": "confirm"}).status_code == 400
    response = client.post("/review", data={"selection": ["node:" + a.node_id, "edge:" + edge.edge_id], "action": "confirm", "reviewer": "李四"}, follow_redirects=False)
    assert response.status_code == 303
    assert store.get_node(a.node_id).status == "confirmed" and store.get_edge(edge.edge_id).status == "confirmed"
    assert store.current_version() == version + 1
    response = client.post("/review", data={"selection": ["node:" + b.node_id, "edge:" + other.edge_id], "action": "reject", "reviewer": "李四"}, follow_redirects=False)
    assert response.status_code == 303
    assert store.get_node(b.node_id).status == "rejected" and store.get_edge(other.edge_id).status == "rejected"
    assert client.post("/review", data={"selection": "node:" + a.node_id, "action": "confirm", "reviewer": "李四"}).status_code == 409


def test_search_date_and_type_filter(web):
    client, _, _ = web
    before = client.get("/kg", params={"q": "硫化氢", "date": "2026-04-01", "type": "Threshold"})
    after = client.get("/kg", params={"q": "硫化氢", "date": "2026-06-03", "type": "Threshold"})
    assert before.status_code == after.status_code == 200
    assert quote("TH.GB46768-2025.gas_alarm_ppm.硫化氢", safe="") not in before.text
    assert quote("TH.GB46768-2025.gas_alarm_ppm.硫化氢", safe="") in after.text and "2026-05-01" in after.text
    assert client.get("/kg", params={"date": "bad"}).status_code == 400


def test_preview_of_new_obligation_preserves_unaffected_count(web):
    client, api, store = web
    from dataclasses import asdict
    original = store.nodes("Obligation", status="confirmed")[0]
    node = asdict(original)
    node["node_id"] = "WEB.新增义务"
    for key in ("rev", "added_in", "removed_in"):
        node.pop(key)
    node["props"] = node["props"] | {"applies_when": "", "check": "true"}
    cs = api.update_propose("测试", "新增义务预览", [{"op": "upsert_node", "node": node}])["变更集"]
    response = client.get("/changes/" + cs)
    assert response.status_code == 200
    assert response.context["unaffected"] == sum(c["subject"] != "DECISION" for c in store.conclusions())


def test_missing_records_and_empty_states():
    store = Store()
    try:
        with TestClient(create_app(Service(store))) as client:
            assert "job_submit" in client.get("/").text
            assert "没有待确认的变更" in client.get("/changes").text
            for path in ("/job/不存在", "/asset/不存在", "/kg/node/不存在", "/changes/不存在"):
                assert client.get(path).status_code == 404
    finally:
        store.close()
