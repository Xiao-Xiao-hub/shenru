"""读取本体定义（data/seed/ontology.yaml），并把受控词表装进图谱。"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from ..store import Node, Store

DEFAULT = Path(__file__).resolve().parents[2] / "data/seed/ontology.yaml"


@lru_cache(maxsize=4)
def load(path: str | None = None) -> dict[str, Any]:
    return yaml.safe_load(Path(path or DEFAULT).read_text(encoding="utf-8"))


def element_keywords(path: str | None = None) -> dict[str, list[str]]:
    return {e["name"]: [e["name"], *e.get("keywords", [])] for e in load(path)["control_elements"]}


def tag_elements(text: str, path: str | None = None) -> dict[str, int]:
    """按关键词给一段文字打“管理环节”标签，返回 {环节: 命中的关键词个数}。"""
    out: dict[str, int] = {}
    for name, kws in element_keywords(path).items():
        hits = sum(1 for k in set(kws) if k in text)
        if hits:
            out[name] = hits
    return out


@lru_cache(maxsize=4)
def _finding_cues(path: str | None = None) -> tuple[re.Pattern[str], re.Pattern[str], dict[str, re.Pattern[str]]]:
    fc = load(path)["finding_cues"]
    return (re.compile(fc["failure"]), re.compile("|".join(fc["mask"])),
            {name: re.compile("|".join(f"(?:{r})" for r in rs)) for name, rs in fc["elements"].items()})


_SENT = re.compile(r"[。；;]")


def tag_findings(text: str, path: str | None = None) -> dict[str, list[str]]:
    """调查报告里的一段认定说的是哪些管理环节没做到。按句判断，只看带“没做到”语气的句子。
    返回 {环节: [命中的原文片段]}，片段用于向确认人展示依据。"""
    failure, mask, cues = _finding_cues(path)
    out: dict[str, list[str]] = {}
    for sent in _SENT.split(re.sub(r"\s+", "", text)):
        if len(sent) < 6 or not failure.search(sent):
            continue
        masked = mask.sub(lambda m: "□" * len(m.group(0)), sent)
        for name, rx in cues.items():
            m = rx.search(masked)
            if m:
                out.setdefault(name, []).append(sent[max(0, m.start() - 6): m.end() + 6])
    return out


def install_vocab(store: Store, version: int, path: str | None = None) -> None:
    onto = load(path)
    for e in onto["control_elements"]:
        store.upsert_node(Node(f"CE.{e['name']}", "ControlElement", e["name"],
                               {"keywords": e.get("keywords", []), "std": e.get("std", {})}, status="confirmed"), version)
    for r in onto["roles"]:
        store.upsert_node(Node(f"ROLE.{r['name']}", "Role", r["name"], {k: v for k, v in r.items() if k != "name"},
                               status="confirmed"), version)
