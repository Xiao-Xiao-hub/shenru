"""用已启动的 DataMate Python 后端读取原文件，与慎入条款逐条对照。"""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import unicodedata

from shenru.assets.normparse import normalize_pdf_text, parse_gb, parse_statute

GB = "gb46768-2025"
MEM = "order13-2023"
DB = "db11t852-2019"


def normalized(s):
    return "".join(unicodedata.normalize("NFKC", s).split())


def reference(slug, raw):
    seed = Path("data/seed")
    if slug == MEM:
        return parse_statute((seed/"norms/MEM13-2023.md").read_text(), "MEM13-2023")
    if slug == GB:
        source = (seed/"gb46768-2025.pdftext.txt").read_text()
        return parse_gb(normalize_pdf_text(source, "GB46768—2025"), "GB46768-2025")
    # 北京文件未登记在种子图谱，选用同一国标解析器，在封面和复审目录之后取正文。
    source = raw.read_text().split("\n1 范围\n", 1)[1]
    source = re.sub(r"(?m)^(?:#{1,3} |!\[|\|).*?$", "", source)
    return parse_gb(normalize_pdf_text("1 范围\n" + source, "DB11/T 852—2019"), "DB11T852-2019")


def prefix(c):
    if c.kind == "item":
        tail = c.no.split(".")[-1]
        return "（" + c.label.split("（")[-1].split("）")[0] + "）" if tail.startswith("I") else tail + ")"
    if c.kind == "para":
        return c.label.split("条")[0] + "条" if c.no.endswith(".P1") else ""
    return c.no


def compare(clauses, chunks):
    texts = [normalized(v) for v in chunks]
    details = []
    for c in clauses:
        if c.kind not in {"clause", "item", "para"} or c.children or not c.text:
            continue
        body = normalized((c.title or "") + c.text)
        unit = normalized(prefix(c)) + body
        exact = [i for i, t in enumerate(texts, 1) if t in {unit, body}]
        contain = [i for i, t in enumerate(texts, 1) if body in t]
        details.append({"条款": c.no, "起止相同切片": exact, "全文所在切片": contain})
    return {"条款数": len(details), "起止相同": sum(bool(r["起止相同切片"]) for r in details),
            "单片含全文": sum(bool(r["全文所在切片"]) for r in details), "明细": details}


def national_examples(clauses, chunks, raw):
    texts = [normalized(c) for c in chunks]
    items = {}
    for letter in "abcdefg":
        key = "4.5.2." + letter
        family = [c for c in clauses if c.no == key or c.no.startswith(key + ".")]
        full = normalized("".join(prefix(c) + c.text for c in family))
        items[letter] = {"独立切片": full in texts, "整项同片": any(full in t for t in texts)}
    table = raw.read_text().split("| 气体名称 | 报警值 |", 1)[1].split("| 注:", 1)[0]
    triples = re.findall(r"(?m)^\| ([^|\n]+?) \| ([\d.]+) \| ([\d.]+) \|", table)
    rows = {}
    for gas, mass, ppm in triples:
        pattern = re.compile(re.escape(gas) + r"[\s|]*" + re.escape(mass) +
                             r"[\s|]+" + re.escape(ppm) + r"(?![\d.])")
        rows[gas] = [i for i, t in enumerate(chunks, 1) if pattern.search(t)]
    return {"列项": items, "附录C同序两数值所在片": rows,
            "同时含所有行的切片": sorted(set.intersection(*(set(i) for i in rows.values())))}


def read_chunks(remote):
    worker = ("import asyncio,json,sys;from app.module.rag.infra.document.processor import load_and_split;"
              "chunks=asyncio.run(load_and_split(sys.argv[1]));"
              "print(json.dumps([c.text for c in chunks],ensure_ascii=False))")
    result = subprocess.check_output(["docker", "exec", "-w", "/app", "datamate-backend-python",
                                      "python", "-c", worker, remote], text=True)
    return json.loads(result.splitlines()[-1])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("raw", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--gb-pdf", type=Path, required=True)
    p.add_argument("--db-pdf", type=Path, required=True)
    args = p.parse_args()
    work = subprocess.check_output(["docker", "exec", "datamate-backend-python",
                                    "mktemp", "-d"], text=True).strip()
    manifest = {r["id"]: r for r in map(json.loads, (args.raw/"manifest.jsonl").read_text().splitlines())}
    result = {}
    for slug in (GB, MEM, DB):
        raw = args.raw/slug/"text.md"
        inputs = [("md", raw)]
        if slug != MEM:
            inputs.append(("pdf", args.gb_pdf if slug == GB else args.db_pdf))
        for fmt, path in inputs:
            digest = sha256(path.read_bytes()).hexdigest()
            if fmt == "pdf":
                assert any(f["sha256"] == digest for f in manifest[slug]["files"]), "原件与清单不符"
            remote = f"{work}/{slug}.{fmt}"
            subprocess.run(["docker", "cp", str(path), "datamate-backend-python:" + remote], check=True)
            chunks = read_chunks(remote)
            clauses = reference(slug, raw)
            report = compare(clauses, chunks)
            if slug == GB:
                report.update(national_examples(clauses, chunks, raw))
            report.update({"输入SHA256": digest, "片数": len(chunks), "切片": chunks})
            result[slug + "." + fmt] = report
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
