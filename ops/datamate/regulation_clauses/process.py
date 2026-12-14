import json
from pathlib import Path
import re

from datamate.core.base_op import Mapper
from .normparse import normalize_pdf_text, parse_gb, parse_statute


class RegulationClauseMapper(Mapper):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.document = kwargs.get("documentId") or ""
        self.registry = json.loads(Path(__file__).with_name("documents.json").read_text(encoding="utf-8"))

    def execute(self, sample):
        name = Path(sample[self.filename_key]).name
        key = (self.document or Path(name).stem).casefold()
        doc = self.registry.get(key)
        if not doc:
            raise ValueError(f"文件未登记，无法标注其版本与有效期：{key}")
        text = sample.get(self.text_key)
        if not text:
            text = Path(sample[self.filepath_key]).read_text(encoding="utf-8-sig")
        if doc["parser"] == "gb":
            if doc["id"] == "DB11T852-2019":
                text = "1 范围\n" + text.split("\n1 范围\n", 1)[1]
            text = re.sub(r"(?m)^(?:#{1,3} |!\[|\|).*?$", "", text)
            clauses = parse_gb(normalize_pdf_text(text, doc["running_head"]), doc["id"])
        else:
            clauses = parse_statute(text, doc["id"])
        if not clauses:
            raise ValueError(f"未识别出条款：{name}")
        records = [{"anchor": c.anchor(doc["id"]), "parent": c.parent, "kind": c.kind,
                    "label": c.label, "title": c.title, "text": c.text,
                    "effective_from": doc["effective_from"], "effective_to": doc.get("effective_to")}
                   for c in clauses]
        sample[self.text_key] = json.dumps(records, ensure_ascii=False)
        sample[self.data_key] = b""
        return sample
