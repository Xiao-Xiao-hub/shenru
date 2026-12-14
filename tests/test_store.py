from shenru.store import Edge, Node, Store, valid_on


def test_validity_window():
    assert valid_on("2024-01-01", None, "2024-01-01")
    assert not valid_on("2024-01-01", None, "2023-12-31")
    assert not valid_on("2013-07-01", "2024-01-01", "2024-01-01")  # 废止当日起不再有效
    assert valid_on("2013-07-01", "2024-01-01", "2023-12-31")
    assert valid_on(None, None, None)


def test_store_order_and_anchor_fields():
    s = Store()
    try:
        v = s.new_version("测试", "混合大小写的节点编号")
        for key in ("b", "A", "a", "B"):
            s.upsert_node(Node(key, "Term", key), v)
        assert [n.node_id for n in s.nodes()] == ["A", "B", "a", "b"]
        s.put_asset("doc", "资料", "样例")
        for key in ("b", "A", "b"):
            s.put_anchor(key, "doc", "正文")
        rows = s.anchors_of("doc")
        assert [r["anchor_id"] for r in rows] == ["A", "b"]
        assert rows[1] == s.get_anchor("b") == {
            "anchor_id": "b", "asset_id": "doc", "kind": "正文", "text": "", "parent": None, "locator": {}}
    finally:
        s.close()


def test_versioned_nodes_and_time_travel():
    s = Store()
    v1 = s.new_version("test", "初版")
    s.upsert_node(Node("OB.1", "Obligation", "应检测", {"check": "a"}, status="confirmed"), v1)
    v2 = s.new_version("test", "改条件")
    s.upsert_node(Node("OB.1", "Obligation", "应检测", {"check": "b"}, status="confirmed"), v2)
    s.upsert_node(Node("OB.2", "Obligation", "应监护", status="confirmed"), v2)
    assert s.get_node("OB.1").props == {"check": "b"} and s.get_node("OB.1").rev == 1
    assert s.get_node("OB.1", version=v1).props == {"check": "a"}
    assert s.get_node("OB.2", version=v1) is None
    assert s.diff(v1, v2) == {"nodes_modified": ["OB.1"], "nodes_added": ["OB.2"], "nodes_removed": [],
                              "edges_modified": [], "edges_added": [], "edges_removed": []}


def test_upsert_same_content_is_noop():
    s = Store()
    v1 = s.new_version("t", "a")
    s.upsert_node(Node("X", "Term", "有限空间"), v1)
    v2 = s.new_version("t", "b")
    assert s.upsert_node(Node("X", "Term", "有限空间"), v2).added_in == v1
    assert s.diff(v1, v2)["nodes_modified"] == []


def test_remove_node_removes_its_edges_and_date_filter():
    s = Store()
    v1 = s.new_version("t", "a")
    s.upsert_node(Node("C.old", "Clause", "59号令第八条", valid_from="2013-07-01", valid_to="2024-01-01"), v1)
    s.upsert_node(Node("C.new", "Clause", "13号令第十条", valid_from="2024-01-01"), v1)
    s.upsert_edge(Edge("C.new", "supersedes", "C.old"), v1)
    assert [n.node_id for n in s.nodes("Clause", on_date="2023-06-01")] == ["C.old"]
    assert [n.node_id for n in s.nodes("Clause", on_date="2024-06-01")] == ["C.new"]
    v2 = s.new_version("t", "b")
    s.remove_node("C.old", v2)
    assert s.edges(src="C.new") == [] and len(s.edges(src="C.new", version=v1)) == 1


def test_ledger_lookup_and_supersede():
    s = Store()
    v1 = s.new_version("t", "a")
    s.put_job("J1", "permit_check", "清淤", {}, {})
    s.put_conclusion("K1", "J1", "OB.1", "satisfied", {}, [("node", "OB.1", 0), ("fact", "gas.initial[0].O2", None)], v1)
    s.put_conclusion("K2", "J1", "OB.2", "violated", {}, [("node", "OB.2", 0)], v1)
    assert s.conclusions_depending_on("node", ["OB.1"]) == ["K1"]
    s.put_conclusion("K1b", "J1", "OB.1", "violated", {}, [("node", "OB.1", 1)], v1)
    assert s.conclusions_depending_on("node", ["OB.1"]) == ["K1b"]
    assert {c["conclusion_id"] for c in s.conclusions("J1")} == {"K1b", "K2"}


def test_related_nodes_respects_shortest_distance_date_and_revision():
    from shenru.api import Service

    s = Store()
    try:
        old = s.new_version("测试", "处罚案例引用条款，条款规定义务")
        for key, kind in [("O", "Obligation"), ("C", "Clause"), ("P", "PenaltyCase"), ("I", "Incident")]:
            s.upsert_node(Node(key, kind, key, valid_to=""), old)
        s.upsert_edge(Edge("O", "stated_in", "C", valid_to=""), old)
        s.upsert_edge(Edge("P", "violates", "C", valid_from="2024-01-01"), old)
        s.upsert_edge(Edge("I", "violates", "C", valid_to="2024-01-01"), old)
        assert s.related_nodes("O", 0) == []
        assert s.related_nodes("不存在", 3) == []
        assert [(r["node_id"], r["depth"]) for r in s.related_nodes("O", 2, rels=["stated_in"])] == [("C", 1)]
        current = s.new_version("测试", "移除案例")
        s.remove_node("P", current)
        def reached(version, date):
            return [(r["node_id"], r["depth"]) for r in s.related_nodes("O", 3, version=version, on_date=date)]
        assert reached(old, "2024-01-01") == [("C", 1), ("P", 2)]
        assert reached(current, "2024-01-01") == [("C", 1)]
        assert reached(current, "2023-12-31") == [("C", 1), ("I", 2)]
        assert Service(s).kg_path("O", "I", 2)["跳数"] == 2
    finally:
        s.close()
