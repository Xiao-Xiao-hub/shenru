import csv
import json
from pathlib import Path

import pytest

from ops.finetune import general_answers, general_eval
from ops.finetune.general_grade import grade_authored, grade_ceval, paired


def make_ceval(root: Path) -> Path:
    val = root / "val"
    val.mkdir(parents=True)
    for subject in range(52):
        with (val / f"subject_{subject:02}_val.csv").open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=["question", "A", "B", "C", "D", "answer"])
            writer.writeheader()
            for row in range(4):
                writer.writerow({"question": f"q {subject} {row}", "A": "a", "B": "b", "C": "c", "D": "d", "answer": "ABCD"[row]})
    return root


def test_ceval_sampling_is_deterministic_and_has_no_question_text(tmp_path: Path):
    cache = make_ceval(tmp_path / "ceval")
    first = general_eval.sample(cache)
    second = general_eval.sample(cache)
    assert first == second
    assert len(first) == 104
    assert all(set(row) == {"dataset", "split", "subject", "row", "answer", "source_sha256"} for row in first)
    assert all("question" not in json.dumps(row) for row in first)
    general_eval.validate_manifest(first)


def test_ceval_manifest_rejects_invalid_shape(tmp_path: Path):
    rows = general_eval.sample(make_ceval(tmp_path / "ceval"))
    rows.pop()
    with pytest.raises(ValueError, match="104"):
        general_eval.validate_manifest(rows)


def expected_answer(question):
    judge = question["judge"]
    if judge["kind"] == "json":
        return json.dumps(judge["expected"], ensure_ascii=False)
    if judge["kind"] in {"exact", "number", "choice"}:
        return judge["expected"]
    if judge["kind"] in {"lines", "table"}:
        return "\n".join(judge["expected"])
    if judge["kind"] == "translation":
        return "早上好" if "A-Za-z" in judge["forbidden"] else "red book"
    if judge["kind"] == "tool":
        return judge.get("answer", "")
    raise AssertionError(judge)


def test_all_twenty_authored_questions_and_grading():
    questions = general_answers.read_authored()
    assert len(questions) == 20
    kinds = [question["judge"]["kind"] for question in questions]
    assert kinds.count("json") == 4  # 两道指定 JSON + 两道抽取 JSON 数组
    assert kinds.count("tool") == 4
    for question in questions:
        expected = question["judge"].get("expected")
        calls = [] if expected is None else ([expected] if question["judge"]["kind"] == "tool" else [])
        assert grade_authored(question, expected_answer(question), calls), question["id"]


@pytest.mark.parametrize("answer,expected", [("a", "A"), (" E ", "E"), ("A。", "A")])
def test_ceval_grading_is_strict_single_letter(answer, expected):
    assert grade_ceval(answer, expected) is (answer.strip().upper() == expected.strip().upper())


def test_tool_and_pair_grading_rejects_wrong_values():
    question = general_answers.read_authored()[16]
    assert not grade_authored(question, "", [{"name": "weather", "arguments": {"city": "上海"}}])
    assert grade_authored(question, "", [{"name": "weather", "arguments": {"city": "北京"}}])
    assert paired({"a": True, "b": False}, {"a": False, "b": True}) == {
        "both_correct": 0, "both_wrong": 0, "wrong_to_right": 1, "right_to_wrong": 1,
    }

def test_format_and_tool_boundaries():
    items = {q["id"]: q for q in general_answers.read_authored()}
    assert grade_authored(items["G005"], "A|B\n:---|---:\n1|2")
    assert not grade_authored(items["G005"], "|A|B|\n|---|\n|1|2|")
    assert not grade_authored(items["G015"], "123")
    assert not grade_authored(items["G020"], "", [])
    assert not grade_authored(items["G002"], "[1, 0, null]")
