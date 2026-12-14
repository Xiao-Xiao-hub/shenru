"""冻结双文件图谱并按人工确认义务逐条汇总候选对照。"""
import argparse
from hashlib import sha256
from collections import Counter
import json
from pathlib import Path
import xml.etree.ElementTree as ET
import yaml


def export(path):
    root = ET.parse(path).getroot()
    keys = {e.get("id"): e.get("attr.name") for e in root.findall("{*}key")}

    def record(e):
        return dict(e.attrib, **{keys[x.get("key")]: x.text for x in e.findall("{*}data")})

    nodes = [record(e) for e in root.findall(".//{*}node")]
    edges = [record(e) for e in root.findall(".//{*}edge")]
    for i, edge in enumerate(edges, 1):
        edge["序号"] = i
    return {"双文件GraphML摘要": sha256(path.read_bytes()).hexdigest(), "实体": nodes, "关系": edges}


def reference():
    gold = {}
    for slug, prefix in [("gb46768", "G"), ("mem13", "M")]:
        rows = yaml.safe_load(Path(f"data/seed/obligations.{slug}.yaml").read_text())["obligations"]
        run, = Path("eval/results").glob(f"e6-{slug}-deepseek-flash-*.json")
        baseline = json.loads(run.read_text())
        missed = set(baseline["identification"]["missed"])
        candidates = baseline["candidates"]
        for idx, row in enumerate(rows, 1):
            gold[f"{prefix}{idx}"] = {k: row[k] for k in ("clause", "subject", "element", "summary")}
            number = row["clause"]
            gold[f"{prefix}{idx}"]["规则未单列条款号"] = number in missed
            gold[f"{prefix}{idx}"]["覆盖该项或其子项的规则候选"] = [
                c["clause"] for c in candidates if number in c["source_clauses"]
                or c["clause"].startswith(number + ".")]
    return gold


def compare(graph, labels):
    gold = reference()
    linked = set()
    for key, row in gold.items():
        evidence = labels.get(key, [])
        for number in evidence:
            edge = graph["关系"][number - 1]
            assert number == edge["序号"]
            assert ("gb46768" if key[0] == "G" else "order13") in edge["file_path"]
        row["支持关系序号"] = evidence
        linked.update(evidence)
    assert not labels.keys() - gold.keys()
    found = Counter(k[0] for k, v in gold.items() if v["支持关系序号"])
    return {"命中国标": found["G"], "命中部令": found["M"], "关系总数": len(graph["关系"]),
            "已对齐关系": len(linked), "未对齐关系": len(graph["关系"]) - len(linked),
            "逐义务": gold}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("snapshot", type=Path, help="双文件的 GraphML 或先前导出的 JSON")
    p.add_argument("directory", type=Path)
    p.add_argument("--labels", type=Path)
    args = p.parse_args()
    if args.snapshot.suffix == ".json":
        graph = json.loads(args.snapshot.read_text())
        results = {}
    else:
        graph = export(args.snapshot)
        results = {"graph.json": graph}
    if args.labels:
        labels = json.loads(args.labels.read_text())
        if labels["双文件GraphML摘要"] != graph["双文件GraphML摘要"]:
            raise ValueError("关系序号只适用于原始双文件快照，请为新快照重新对齐")
        results["graph-comparison.json"] = compare(graph, labels["对照记录"])
    for name, result in results.items():
        (args.directory / name).write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
