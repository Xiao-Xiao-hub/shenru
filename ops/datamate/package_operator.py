"""从当前仓库打包解析器、文件登记信息和许可证，生成独立的 DataMate 算子包。"""
import argparse
from io import BytesIO
import json
from pathlib import Path
import tarfile
import yaml


def build(output, manifest):
    root = Path(__file__).resolve().parents[2]
    registry = {}
    for doc in yaml.safe_load((root/"data/seed/documents.yaml").read_text())["documents"]:
        if doc["parser"] not in {"gb", "statute"}:
            continue
        item = {k: doc.get(k) for k in ("id", "parser", "running_head", "effective_from", "effective_to")}
        for key in (doc["id"], Path(doc["text"].removeprefix("seed:")).stem):
            registry[key.casefold()] = item
    registry["order13-2023"] = registry["mem13-2023"]
    local = next(r for r in map(json.loads, manifest.read_text().splitlines()) if r["id"] == "db11t852-2019")
    registry[local["id"]] = {"id": "DB11T852-2019", "parser": "gb", "running_head": "DB11/T 852—2019",
                             "effective_from": local["effective_date"], "effective_to": local["repeal_date"]}
    with tarfile.open(output, "x") as tar:
        for name in ("metadata.yml", "__init__.py", "process.py"):
            tar.add(Path(__file__).with_name("regulation_clauses")/name, arcname=name)
        tar.add(root/"shenru/assets/normparse.py", arcname="normparse.py")
        tar.add(root/"LICENSE", arcname="LICENSE")
        data = json.dumps(registry, ensure_ascii=False).encode("utf-8")
        member = tarfile.TarInfo("documents.json")
        member.size = len(data)
        tar.addfile(member, BytesIO(data))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("destination", type=Path, help="存放新算子包的目录")
    p.add_argument("manifest", type=Path)
    a = p.parse_args()
    build(a.destination / "regulation_clauses.tar", a.manifest)
