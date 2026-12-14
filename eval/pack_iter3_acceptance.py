"""冻结后只检查完整性并输出汇总，不显示内部验证或报告逐题内容。"""
import hashlib
import json
import subprocess
from collections import Counter
from eval.pack_iter3 import ROOT, OUT, questions, write


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def main():
    freeze = read(OUT / "freeze.json")
    checks = {p: hashlib.sha256((ROOT/p).read_bytes()).hexdigest() == digest
              for p, digest in freeze["源码哈希"].items()}
    for p in ("data/eval/e5_qa.jsonl", "data/eval/e5_qa_dev2.jsonl"):
        original = subprocess.check_output(["git", "show", "6d12810:"+p], cwd=ROOT)
        checks[p] = original.replace(b"\r\n", b"\n") == (ROOT/p).read_bytes().replace(b"\r\n", b"\n")
    summaries, disputes = [], []
    for model in ("deepseek-flash", "glm-5.3"):
        for split, expected in (("tune", 60), ("internal", 60), ("old40", 40), ("report80", 80)):
            dest = OUT/"online/frozen"/model/split
            manifest = read(dest/"run-config.json")
            assert manifest["配置"] == freeze["配置"]
            assert all(digest == freeze["源码哈希"][p] for p, digest in manifest["源码"].items())
            answers = [json.loads(s) for s in (dest/"answers.jsonl").read_text(encoding="utf-8").splitlines()]
            details = read(dest/"details.json")
            summary = details["双评审"]["总体"]
            gold_ids = {q["id"] for q in questions(split)}
            assert len(answers) == len({r["id"] for r in answers}) == expected
            assert {r["id"] for r in answers} == gold_ids
            assert all(r.get("answer") and not r.get("error") for r in answers)
            assert len(details["rows"]) == summary["原口径分母"] == expected
            assert {r["id"] for r in details["rows"]} == gold_ids
            assert summary["复核一致部分分母"] + summary["争议数"] == expected
            assert all(r["strict"] is not None for r in details["rows"])
            sizes = [c["chars"] for r in answers for c in r["tool_calls"] if c.get("tool") == "regulation_lookup"]
            errors = 0
            for r in answers:
                for item in r.get("tool_results", []):
                    payload = json.loads(item["result"])
                    errors += isinstance(payload, dict) and "错误" in payload
            assert sizes and max(sizes) <= 8500
            models, review_models = Counter(), Counter()
            for r in details["rows"]:
                for verdict in r["dual"]["initial"].values():
                    models[verdict["model"]] += 1
                for verdict in (r["dual"].get("review") or {}).values():
                    review_models[verdict["model"]] += 1
                if not r["dual"]["final_agreed"]:
                    disputes.append({"作答模型": model, "子集": split, "题号": r["id"], "复核": r["dual"]})
            summaries.append({"作答模型": model, "子集": split, "题数": expected,
                              "最大工具包字符": max(sizes), "工具错误": errors,
                              "初判模型计数": dict(models), "复判模型计数": dict(review_models),
                              "争议数": summary["争议数"]})
    assert all(checks.values())
    report = read(OUT/"stages/report-frozen.json")["子集"]["report80"]["总体"]
    assert report["题数"] == 80 and report["包最大字符"] <= 8500
    write(OUT/"disputes.json", disputes)
    result = {"冻结与题库核验": checks, "完整性": summaries, "总回答数": sum(s["题数"] for s in summaries),
              "争议总数": len(disputes), "报告覆盖": report,
              "限制": "内部验证非干净留出；报告仅汇总；没有读取独立验证集；未测试本地小模型或部署。"}
    write(OUT/"acceptance.json", result)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
