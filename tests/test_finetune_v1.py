import json
import sqlite3
from collections import Counter
from datetime import datetime
from threading import Event

import pytest

from ops.finetune import common
from ops.finetune.v1_dedup import gas_limits
from ops.finetune.v1_export import groups, release_items, split
from ops.finetune.v1_sources import OUT

# 依赖微调合成数据（data/finetune/v1/ 下的大文件）的测试；公开仓库不带这些文件时自动跳过
needs_v1_data = pytest.mark.skipif(
    not all((OUT / n).exists() for n in ("v0_ids.json", "provenance.jsonl", "with_v0/provenance.jsonl")),
    reason="缺少 data/finetune/v1 合成数据（公开仓库不分发）",
)


def sample(i, nodes, missing=False):
    return {
        "id": str(i),
        "kind": "无答案或越界" if missing else "多跳",
        "source_ids": nodes,
        "missing": missing,
        "tokens": [20, 30] if i % 2 else [40],
    }


@needs_v1_data
def test_split_keeps_transitive_components_and_both_turns():
    items = [sample(i, [str(i)]) for i in range(60)]
    items += [sample(60, ["0", "1"]), sample(61, ["1", "2"])]
    assert any(set(g) == {"0", "1", "2", "60", "61"} for g in groups(items))
    chosen = split(items)
    assert split(items) == chosen
    train = {n for r in items if r["id"] not in chosen for n in r["source_ids"]}
    val = {n for r in items if r["id"] in chosen for n in r["source_ids"]}
    assert val and train.isdisjoint(val)
    size = sum(len(r["tokens"]) for r in items)
    assert (
        abs(sum(len(r["tokens"]) for r in items if r["id"] in chosen) - size * 0.05)
        <= 1
    )


@needs_v1_data
def test_release_caps_refusals_without_splitting_questions():
    pool = [sample(i, [str(i)], i < 10) for i in range(20)]
    pool[3]["kind"] = "案例或事故"
    accepted = release_items(pool)
    assert 3 in {int(r["id"]) for r in accepted}
    total = sum(len(r["tokens"]) for r in accepted)
    assert (
        0.10 <= sum(len(r["tokens"]) for r in accepted if r["missing"]) / total <= 0.20
    )
    assert {r["id"] for r in release_items(list(reversed(pool)))} == {
        r["id"] for r in accepted
    }


def test_units_alone_do_not_create_a_second_question():
    gases = ["二甲苯", "甲苯", "苯"]
    assert gas_limits("二甲苯报警设定值用ppm表示", gases) == {"二甲苯"}
    assert gas_limits("二甲苯报警设定值用mg/m³表示", gases) == {"二甲苯"}
    assert not gas_limits("二甲苯进货台账有哪些字段", gases)


def test_model_budget_and_read_only_recovery(tmp_path, monkeypatch):
    monkeypatch.setattr(common, "WORK", tmp_path)
    monkeypatch.setattr(common, "_balance_exhausted", Event())
    with pytest.raises(ValueError, match="只允许"):
        common.request(common.GLM, "评审", "V10001", [], 20)
    monkeypatch.setenv("FINETUNE_CACHE_ONLY", "1")
    with pytest.raises(common.MissingResponse):
        common.request(common.DS, "评审", "V10001", [], 20)
    assert not (tmp_path / "usage.sqlite").exists()
    monkeypatch.delenv("FINETUNE_CACHE_ONLY")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "离线测试占位")
    # 提前写入模拟费用，断言在任何 HTTP 请求之前生效。
    with sqlite3.connect(tmp_path / "usage.sqlite") as db:
        db.execute(
            "create table usage(id integer primary key,item,stage,model,state,amount real,tokens,seconds real,started)"
        )
        db.execute("insert into usage(amount) values(200)")
        db.execute("create table finalized(item text primary key, dialogues integer)")
    with pytest.raises(RuntimeError, match="200 元"):
        common.request(common.DS, "评审", "V10001", [], 20)
    with sqlite3.connect(tmp_path / "usage.sqlite") as db:
        db.execute("insert into finalized values('以前入选',1500)")
        db.execute("update usage set amount=200")
    with pytest.raises(RuntimeError, match="200 元"):
        common.request(common.DS, "评审", "V10001", [], 20)


def test_price_uses_beijing_request_time():
    factor = common.billing_factor
    assert factor(datetime.fromisoformat("2026-11-23T01:00:00+00:00")) == 1
    assert factor(datetime.fromisoformat("2026-11-23T04:00:00+00:00")) == 0.5
    assert factor(datetime.fromisoformat("2026-11-22T09:59:00+00:00")) == 0.5


@needs_v1_data
def test_published_dataset_has_lineage_and_holdout_isolation():
    lineage = [
        json.loads(line) for line in (OUT / "provenance.jsonl").read_text().splitlines()
    ]
    excluded = set().union(
        *json.loads((OUT / "holdout.json").read_text())["excluded"].values()
    )
    nodes = {}
    for side in ("train", "val"):
        subset = [r for r in lineage if r["split"] == side]
        nodes[side] = {node for r in subset for node in r["source_ids"]}
        assert nodes[side] == set(
            json.loads((OUT / f"{side}.sources.json").read_text())
        )
        assert nodes[side].isdisjoint(excluded)
        assert [r["line"] for r in subset] == list(range(1, len(subset) + 1))
        for framework in ("swift", "factory"):
            with (OUT / f"{side}.{framework}.jsonl").open() as file:
                assert sum(1 for _ in file) == len(subset)
    assert nodes["train"].isdisjoint(nodes["val"])
    rejected = set(json.loads((OUT / "audit_veto_ids.json").read_text()))
    assert all(
        r["tokens"] == sum(n for _, n in r["parts"]) <= 8192
        and r["id"] not in rejected
        and r["teacher"] == r["reviewer"] == common.DS
        for r in lineage
    )
    assert (
        Counter(r["split"] for r in lineage)
        == json.loads((OUT / "stats.json").read_text())["训练验证"]
    )


def test_search_plan_cannot_supply_its_own_deadline_as_evidence():
    from ops.finetune.v1_export import unconfirmed_plan_deadline

    row = {
        "question": "接到报告后怎样上报？",
        "plan": '["核查2小时上报时限"]',
        "views": [
            {
                "args": {"queries": ["核查2小时上报时限"]},
                "result": {"原文": "应立即上报"},
            }
        ],
    }
    assert unconfirmed_plan_deadline(row)
    assert not unconfirmed_plan_deadline(
        row | {"question": "有人声称时限是2小时，有依据吗？"}
    )


def test_fixed_split_keeps_old_dialogues_and_excludes_bridging_material():
    old = [
        {"id": "0", "split": "val", "source_ids": ["v"]},
        {"id": "1", "split": "train", "source_ids": ["t"]},
    ]
    pool = [
        sample(0, ["v"], True),
        sample(1, ["t"]),
        sample(2, ["v", "new"]),
        sample(3, ["new", "t"]),
        sample(4, ["v"]),
    ]
    pool += [sample(i, [str(i)], i < 15) for i in range(5, 60)]
    included = release_items(pool, old)
    assert "0" in {r["id"] for r in included} and "2" not in {r["id"] for r in included}
    val = split(included, old)
    assert {"0", "4"} <= val and "1" not in val
    t = {n for r in included if r["id"] not in val for n in r["source_ids"]}
    v = {n for r in included if r["id"] in val for n in r["source_ids"]}
    assert not t & v


@needs_v1_data
def test_first_training_release_is_preserved_byte_for_byte():
    original = json.loads((OUT / "v0_ids.json").read_text())
    assert len(original) == 341
    assert Counter(r["split"] for r in original) == {"train": 324, "val": 17}
    archive = OUT / "with_v0"
    manifest = {
        (r["id"], r["part"]): r
        for r in map(
            json.loads, (archive / "provenance.jsonl").read_text().splitlines()
        )
    }
    for side in ("train", "val"):
        for framework in ("swift", "factory"):
            with (archive / f"{side}.{framework}.jsonl").open() as file:
                for before in sorted(
                    (r for r in original if r["split"] == side), key=lambda r: r["line"]
                ):
                    now = manifest[(before["id"], before["part"])]
                    assert (now["sha256"], now["split"], now["line"]) == (
                        before["sha256"],
                        side,
                        before["line"],
                    )
                    assert (
                        common.sha(next(file).rstrip("\n"))
                        == before[framework + "_sha256"]
                    )


@needs_v1_data
def test_training_view_excludes_flagged_history_without_moving_any_dialogue():
    def rows(path):
        return {
            (r["id"], r["part"]): r
            for r in map(json.loads, path.read_text().splitlines())
        }

    archive = rows(OUT / "with_v0/provenance.jsonl")
    clean = rows(OUT / "provenance.jsonl")
    rejected = {
        (r["id"], r["part"])
        for r in json.loads((OUT / "v0_review_exclusions.json").read_text())
    }
    assert set(archive) - set(clean) == rejected
    assert all(r["训练有效"] == (k in clean) for k, r in archive.items())
    assert all(
        (r["split"], r["sha256"]) == (archive[k]["split"], archive[k]["sha256"])
        for k, r in clean.items()
    )


def test_mandatory_penalty_is_not_rephrased_as_discretionary():
    from ops.finetune.v1_grade import program

    row = {
        "kind": "罚则",
        "question": "如何处罚？",
        "missing": False,
        "plan": '["罚款"]',
        "views": [
            {
                "result": {
                    "原文": "处五万元以下罚款",
                    "其他检索结果": [{"原文": "可以处五万元以下罚款"}],
                }
            }
        ],
        "answer": "可处五万元以下罚款。",
    }
    assert any("确定金额档次" in s for s in program(row))
    assert not program(row | {"answer": "处五万元以下罚款。"})


def test_plan_money_and_refusal_intent_use_the_original_evidence():
    from ops.finetune.v1_export import additional_findings

    row = {
        "kind": "罚则",
        "question": "处罚金额是多少？",
        "plan": '["处五万元罚款"]',
        "views": [{"args": {"query": "五万元"}, "result": {"原文": "处十五万元罚款"}}],
    }
    assert any("罚款金额" in e for e in additional_findings(row))
    assert not additional_findings(row | {"plan": '["处十五万元罚款"]'})
    row.update(
        kind="无答案或越界",
        question="当天没有台账，该记录应当如何补正？",
        plan='["查询当班记录"]',
    )
    assert any("一般合规" in e for e in additional_findings(row))
    assert not additional_findings(
        row | {"question": "合规负责人询问：当班实际签收人是谁？"}
    )
