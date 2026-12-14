"""逐张量比对 v1 和 B2c 的上游 GGUF，并核对 Ollama 拆分后的量化配方。"""

import argparse
import csv
import hashlib
from contextlib import ExitStack
import json
import mmap
from collections import Counter
from pathlib import Path

from gguf_to_ollama import Header, parts, sha256, value


def layout_types(header):
    meta = header.meta
    key_rows = value(meta["qwen35.ssm.state_size"]) * value(meta["qwen35.ssm.group_count"])
    value_rows = value(meta["qwen35.ssm.inner_size"])
    heads = value(meta["qwen35.ssm.time_step_rank"])
    return {
        item.name: (list(item.shape), item.kind)
        for tensor in header.tensors.values()
        for item in parts(tensor, key_rows, value_rows, heads)
    }


def payload_digest(data, header, tensor):
    start = header.start + tensor.offset
    end = start + tensor.size
    if end > len(data):
        raise ValueError(f"张量截断 {tensor.name}")
    return hashlib.sha256(memoryview(data)[start:end]).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("v1", "b2c", "official_inventory", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    left, right = Header.read(args.v1), Header.read(args.b2c)
    if left.tensors != right.tensors or left.alignment != right.alignment:
        raise ValueError("张量名、形状、类型、偏移或对齐方式不同")
    diff = {
        k: [value(h.meta[k]) if k in h.meta else None for h in (left, right)]
        for k in sorted(left.meta.keys() | right.meta.keys())
        if left.meta.get(k) != right.meta.get(k)
    }
    if any(k != "general.name" and not k.startswith("general.source.") for k in diff):
        raise ValueError(f"元数据不一致 {list(diff)}")
    rows = []
    with ExitStack() as stack:
        maps = []
        for path in (args.v1, args.b2c):
            stream = stack.enter_context(path.open("rb"))
            maps.append(stack.enter_context(mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ)))
        ad, bd = maps
        if not diff and ad[:left.start] != bd[:right.start]:
            raise ValueError("元数据项相同，但文件头字节存在差异")
        if len(ad) - left.start != len(bd) - right.start:
            raise ValueError("张量区长度不同")
        offset = 0
        for tensor in sorted(left.tensors.values(), key=lambda t: t.offset):
            if tensor.offset < offset:
                raise ValueError(f"张量位置重叠 {tensor.name}")
            if ad[left.start+offset:left.start+tensor.offset] != bd[right.start+offset:right.start+tensor.offset]:
                raise ValueError(f"张量间填充不同 {tensor.name}")
            offset = tensor.offset + tensor.size
            one = payload_digest(ad, left, tensor)
            two = payload_digest(bd, right, right.tensors[tensor.name])
            rows.append((tensor.name, "×".join(map(str, tensor.shape)), tensor.kind, tensor.size, one, two))
        if ad[left.start + offset:] != bd[right.start + offset:]:
            raise ValueError("文件尾部填充不同")
    official = json.loads(args.official_inventory.read_text())["张量"]
    split = layout_types(right)
    assert split == layout_types(left)
    assert split.keys() == official.keys()
    assert all(shape == official[k]["形状"] for k, (shape, _) in split.items())
    quant_diff = {k: [kind, official[k]["类型"]] for k, (_, kind) in split.items() if kind != official[k]["类型"]}
    assert len(quant_diff) == 12 and all(k.endswith(".attn_gate.weight") and v == [14, 12] for k, v in quant_diff.items())
    changed = sum(one != two for *_, one, two in rows)
    assert changed > 0
    with (args.output / "tensors.csv").open("w", newline="") as out:
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(["张量名", "形状", "GGML类型", "字节数", "v1_SHA256", "B2c_SHA256"])
        writer.writerows(rows)
    stats = dict(张量数=len(rows), 张量值不同=changed, 张量值相同=len(rows)-changed,
                 张量类型数量=dict(Counter(t.kind for t in right.tensors.values())),
                 v1元数据键数=len(left.meta), B2c元数据键数=len(right.meta), 元数据差别=diff,
                 拆分后张量数=len(split), 拆分后与官方类型不同=quant_diff,
                 v1_SHA256=sha256(args.v1), B2c_SHA256=sha256(args.b2c), 字节数=args.b2c.stat().st_size)
    (args.output / "structure.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
