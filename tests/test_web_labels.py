"""查看端的中文读法：字段、状态和核对规则不能把内部写法露给读者。"""
import re
from html import unescape
from pathlib import Path
from urllib.parse import quote

import pytest
import yaml
from starlette.testclient import TestClient
from conftest import isolate_demo_database

from shenru.api import STATUS_CN, Service
from shenru.store import Node, Store
from shenru.web import labels as L
from shenru.web.app import create_app
from shenru.web.demo import create_demo

SEED = Path(__file__).resolve().parents[1] / "data/seed"
SPEC_KEYS = {"type", "desc", "values", "item", "source"}
ASCII_NAME = re.compile(r"[A-Za-z_]{3,}")
UNITS = ("ppm", "LEL", "mg/m")


def schema_paths() -> list[str]:
    """job_facts.schema.yaml 里的全部字段路径（列表项的下级字段也算）。"""
    out: list[str] = []

    def walk(prefix: str, node) -> None:
        if isinstance(node, dict) and not (SPEC_KEYS & node.keys()):
            for key, child in node.items():
                walk(f"{prefix}.{key}", child)
            return
        out.append(prefix)
        if isinstance(node, dict) and isinstance(node.get("item"), dict):
            out.extend(f"{prefix}.{key}" for key in node["item"])

    for section, body in yaml.safe_load((SEED / "job_facts.schema.yaml").read_text(encoding="utf-8"))["sections"].items():
        walk(section, body)
    return out


def test_every_schema_field_has_a_chinese_name():
    paths = schema_paths()
    assert len(paths) > 120
    missing = [p for p in paths if p not in L.FIELDS]
    assert not missing, f"labels.FIELDS 缺少这些字段的中文名：{missing}"
    assert not [s for s in {p.split(".")[0] for p in paths} if s not in L.SECTIONS]
    for path in paths:
        text = L.field_text(path)
        assert not ASCII_NAME.search(re.sub("|".join(UNITS) + "|GB", "", text)), (path, text)


def test_field_reading_handles_rows_and_material_anchors():
    f = L.field("gas.pre_entry[2].H2S")
    assert f["材料"] == "气体检测记录表" and "第 3 条" in f["字段"] and "硫化氢" in f["字段"]
    spot = L.anchor_spot("DEMO-SEWAGE-GAS.gas#recheck.3.H2S")
    assert spot == {"材料": "气体检测记录表", "位置": "作业前再次检测第 3 条 · 硫化氢（ppm）", "路径": "gas.recheck[2].H2S"}
    assert L.anchor_spot("GB46768-2025#5.9.1") is None
    assert L.field("unknown.thing")["字段"] == "thing"      # 不认识的字段不报错，原样给出
    assert L.cn(13) == "13" and L.cn("blocking") == "否决项" and L.key_cn("kind", "Clause") == "层级"


def test_every_seed_rule_reads_as_chinese():
    rules = set()
    for file in SEED.glob("obligations.*.yaml"):
        seed = yaml.safe_load(file.read_text(encoding="utf-8"))
        for ob in seed["obligations"]:
            rules.update(e for e in (ob.get("applies_when"), ob.get("check")) if e)
        rules.update(r["when"] for r in seed.get("derive") or [])
    assert len(rules) > 100
    for rule in rules:
        text = L.read_expr(rule)
        assert text, rule
        assert not ASCII_NAME.search(re.sub("|".join(UNITS), "", text)), (rule, text)
    text = L.read_expr("all_of(gas.pre_entry, 'H2S <= limit(\"gas_alarm_ppm\", \"硫化氢\")')")
    assert "进入前最后一次检测" in text and "每一条都满足" in text and "≤" in text
    assert L.read_expr("") is None and L.read_expr("not a valid (") is None


@pytest.fixture(scope="module")
def web(tmp_path_factory, request):
    isolate_demo_database(request)
    path = tmp_path_factory.mktemp("labels") / "demo.db"
    create_demo(path)
    store = Store(path)
    api = Service(store)
    client = TestClient(create_app(api))
    yield client, api, store
    client.close()
    store.db.close()


def visible_text(html: str) -> str:
    """读者看得到的文字：去掉标签、提示文字和折叠起来的原始表达式。"""
    html = re.sub(r"<(script|style|code)\b.*?</\1>", " ", html, flags=re.S)
    return unescape(re.sub(r"<[^>]+>", " ", html))


def test_main_pages_show_no_internal_paths_or_status_codes(web):
    client, api, store = web
    change = api.pending_changes()["待确认"][0]["change_set_id"]
    pages = ["/", "/job/DEMO-SEWAGE-GAS", "/job/DEMO-SEWAGE-BRIEF", "/job/DEMO-SEWAGE-CONFLICT", "/changes/" + change,
             "/kg/node/" + quote("GB46768-2025#5.9.1", safe=""), "/kg/node/OB.GB46768-2025.5.9.1.c",
             "/kg/node/DOC.GB46768-2025", "/asset/DEMO-SEWAGE-GAS.gas"]
    texts = {p: visible_text(client.get(p).text) for p in pages}
    result = client.post("/violation", data={"facts": "作业前未进行气体检测", "date": "2026-06-03", "industry": "轻工"})
    texts["/violation"] = visible_text(result.text)
    sections = "|".join(L.SECTIONS)
    internal = re.compile(rf"\b(?:{sections})\.[a-z_]+|\b(?:OB|TH|DOC|CE|ROLE)\.[\w.\-]+|\bDECISION\b|[a-z]+_[a-z_]+\(")
    codes = re.compile("|".join(rf"\b{c}\b" for c in [*STATUS_CN, "blocking", "upsert_node", "gas_alarm_ppm", "enterprise_alarm_ppm", "enterprise_value"]))
    for page, text in texts.items():
        ids = "编号 " + r"\S+"       # 节点和变更的编号放在次要位置，属于有意保留
        text = re.sub(ids, " ", text)
        assert not internal.search(text), (page, internal.search(text).group(0))
        assert not codes.search(text), (page, codes.search(text).group(0))


def test_job_report_leads_with_verdict_then_groups_in_order(web):
    client, _, _ = web
    html = client.get("/job/DEMO-SEWAGE-GAS").text
    text = visible_text(html)
    order = [text.index(word) for word in ("不得作业", "否决项问题", "整改项问题", "需现场确认", "已满足", "结论历史")]
    assert order == sorted(order)
    assert "1 项否决项的材料表明没有做到" in text
    assert "气体检测记录表" in text and "进入前最后一次检测" in text and "硫化氢（ppm）" in text
    assert 'title="内部字段：gas.pre_entry"' in html         # 内部路径只留在悬停提示里
    brief = visible_text(client.get("/job/DEMO-SEWAGE-BRIEF").text)
    assert "需补证" in brief and "没有提供 安全交底记录" in re.sub(r"\s+", " ", brief)
    ok = visible_text(client.get("/job/DEMO-SEWAGE-OK").text)
    assert "否决项全部满足" in ok


def test_home_explains_what_and_where_to_start(web):
    client, _, store = web
    text = re.sub(r"\s+", " ", visible_text(client.get("/").text))
    for phrase in ("作业核查", "违法认定", "知识更新", "已登记 4 项作业", "1 条变更等待人工确认", "知识库里有什么"):
        assert phrase in text, phrase
    assert f"义务 {len(store.nodes('Obligation'))}" in text


def test_review_is_paged_and_diff_is_summarised(web):
    client, _, store = web
    for i in range(45):
        store.upsert_node(Node(f"TEST.分页候选{i:02d}", "Term", f"分页候选 {i:02d}", status="candidate"), store.current_version())
    store.db.commit()
    first, second = client.get("/review").text, client.get("/review?page=2").text
    assert first.count('name="selection"') == 40 and second.count('name="selection"') == 5
    assert "共 45 条候选" in first and "第 1 / 2 页" in first
    assert client.get("/review?page=x").status_code == 400
    diff = visible_text(client.get("/versions/0/1").text)
    assert "按类别汇总" in diff and "新增节点" in diff and "其余" in diff
