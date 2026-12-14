"""把指定版本上游的 Qwen3.5 9B 文本 GGUF 转成 Ollama 0.34.3 布局。"""
from __future__ import annotations

import hashlib
import json
import math
import re
import struct
from dataclasses import dataclass
from pathlib import Path

# GGUF v3 规范中的标量、量化块（元素数，字节数）。
SCALARS = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f",
           7: "?", 10: "Q", 11: "q", 12: "d"}
BLOCKS = {0: (1, 4), 1: (1, 2), 8: (32, 34), 12: (256, 144),
          13: (256, 176), 14: (256, 210), 30: (1, 2)}


def read_struct(f, fmt):
    return struct.unpack("<" + fmt, f.read(struct.calcsize("<" + fmt)))


def read_string(f):
    size, = read_struct(f, "Q")
    data = f.read(size)
    if len(data) != size:
        raise ValueError("GGUF 字符串截断")
    return data


def skip_value(f, kind, count=1):
    if kind in SCALARS:
        f.seek(struct.calcsize("<" + SCALARS[kind]) * count, 1)
    elif kind == 8:
        for _ in range(count):
            size, = read_struct(f, "Q")
            f.seek(size, 1)
    elif kind == 9 and count == 1:
        item, n = read_struct(f, "IQ")
        skip_value(f, item, n)
    else:
        raise ValueError(f"未知 GGUF 元数据类型 {kind}")


def align(n, boundary):
    return (n + boundary - 1) // boundary * boundary


@dataclass(frozen=True)
class Tensor:
    name: str
    shape: tuple[int, ...]  # GGML 顺序，最快变化维在前
    kind: int
    offset: int

    @property
    def size(self):
        block, size = BLOCKS[self.kind]
        if self.shape[0] % block:
            raise ValueError(f"{self.name} 的每行未对齐量化块")
        return math.prod(self.shape) // block * size


@dataclass
class Header:
    meta: dict[str, bytes]  # 含类型标签的原始值，保留词表字节和数值精度
    tensors: dict[str, Tensor]
    start: int
    alignment: int

    @classmethod
    def read(cls, path):
        meta, tensors = {}, {}
        with Path(path).open("rb") as f:
            if f.read(4) != b"GGUF" or read_struct(f, "I") != (3,):
                raise ValueError("需要小端 GGUF v3 文件")
            nt, nk = read_struct(f, "QQ")
            for _ in range(nk):
                key = read_string(f).decode()
                start = f.tell()
                kind, = read_struct(f, "I")
                skip_value(f, kind)
                end = f.tell()
                f.seek(start)
                meta[key] = f.read(end - start)
            for _ in range(nt):
                name = read_string(f).decode()
                dims, = read_struct(f, "I")
                shape = read_struct(f, "Q" * dims)
                kind, offset = read_struct(f, "IQ")
                tensors[name] = Tensor(name, shape, kind, offset)
            alignment = value(meta["general.alignment"]) if "general.alignment" in meta else 32
            start = align(f.tell(), alignment)
        if len(meta) != nk or len(tensors) != nt:
            raise ValueError("重复的 GGUF 键或张量名")
        return cls(meta, tensors, start, alignment)


def value(raw):
    kind, = struct.unpack_from("<I", raw)
    if kind in SCALARS:
        return struct.unpack_from("<" + SCALARS[kind], raw, 4)[0]
    if kind == 8 and len(raw) < 2048:
        return raw[12:].decode()
    if kind == 9:
        item, n = struct.unpack_from("<IQ", raw, 4)
        if item in SCALARS and n <= 64:
            return list(struct.unpack_from("<" + SCALARS[item] * n, raw, 16))
    return {"字节数": len(raw), "SHA256": hashlib.sha256(raw).hexdigest()}


def inventory(header):
    return {
        "元数据": {k: {"类型": struct.unpack_from("<I", v)[0], "值": value(v)}
                   for k, v in sorted(header.meta.items())},
        "张量": {k: {"形状": t.shape, "类型": t.kind}
                 for k, t in sorted(header.tensors.items())},
    }


def parts(t, key_rows, value_rows, heads):
    prefix, dot, suffix = t.name.rpartition(".")
    if not dot or suffix != "weight":
        return [t]
    layer, _, role = prefix.rpartition(".")
    if role == "attn_qkv_gate":
        targets = [("attn_qkv", 2 * key_rows + value_rows), ("attn_gate", value_rows)]
    elif role == "ssm_beta_alpha":
        targets = [("ssm_beta", heads), ("ssm_alpha", heads)]
    else:
        return [t]
    if len(t.shape) != 2 or t.shape[1] != sum(n for _, n in targets):
        raise ValueError(f"合并张量的行数不匹配：{t.name} {t.shape}")
    tensors = []
    offset = t.offset
    for name, rows in targets:
        item = Tensor(f"{layer}.{name}.weight", (t.shape[0], rows), t.kind, offset)
        tensors.append(item)
        offset += item.size
    return tensors


def layout(src, ref, file_size):
    if value(src.meta["general.architecture"]) != "qwen35":
        raise ValueError("需要 Qwen3.5 文本 GGUF")
    if value(src.meta["qwen35.block_count"]) != 32 or value(src.meta["qwen35.embedding_length"]) != 4096:
        raise ValueError("仅验证过 Qwen3.5 9B")
    for key in src.meta.keys() | ref.meta.keys():
        if key.startswith("qwen35.") or key in {
            "general.architecture", "tokenizer.ggml.tokens", "tokenizer.ggml.merges",
            "tokenizer.ggml.token_type", "tokenizer.chat_template",
        }:
            if src.meta.get(key) != ref.meta.get(key):
                raise ValueError(f"与官方 9B 基座不符：{key}")
    key_rows = value(src.meta["qwen35.ssm.state_size"]) * value(src.meta["qwen35.ssm.group_count"])
    values = value(src.meta["qwen35.ssm.inner_size"])
    heads = value(src.meta["qwen35.ssm.time_step_rank"])
    plan = []
    previous_end = 0
    for t in sorted(src.tensors.values(), key=lambda t: t.offset):
        if t.offset < previous_end or src.start + t.offset + t.size > file_size:
            raise ValueError(f"张量数据重叠或截断：{t.name}")
        previous_end = t.offset + t.size
        plan.extend(parts(t, key_rows, values, heads))
    expected = {k: t.shape for k, t in ref.tensors.items()}
    if len(plan) != len(expected) or {t.name: t.shape for t in plan} != expected:
        raise ValueError("改写后有重复、缺失、多余张量或形状不符")
    return plan


def pack_string(s):
    data = s.encode()
    return struct.pack("<Q", len(data)) + data


def write_gguf(src_file, dst, header, plan):
    dst.write(b"GGUF" + struct.pack("<IQQ", 3, len(plan), len(header.meta)))
    for key, raw in header.meta.items():
        dst.write(pack_string(key) + raw)
    offset = 0
    for t in plan:
        dst.write(pack_string(t.name) + struct.pack("<I", len(t.shape)))
        dst.write(struct.pack("<" + "Q" * len(t.shape), *t.shape))
        dst.write(struct.pack("<IQ", t.kind, offset))
        offset += align(t.size, header.alignment)
    dst.write(bytes(-dst.tell() % header.alignment))
    for t in plan:
        src_file.seek(header.start + t.offset)
        remaining = t.size
        while remaining:
            chunk = src_file.read(min(4 << 20, remaining))
            if not chunk:
                raise ValueError(f"张量数据截断：{t.name}")
            dst.write(chunk)
            remaining -= len(chunk)
        dst.write(bytes(-t.size % header.alignment))


def sha256(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def publish(path, contents):
    """独占发布小文件；重复执行时校验已有内容。"""
    if path.exists():
        if path.read_bytes() != contents:
            raise FileExistsError(f"已有不同的文件：{path}")
        return
    with path.open("xb") as out:
        out.write(contents)


def convert(source, reference, target):
    src, ref = Header.read(source), Header.read(reference)
    plan = layout(src, ref, source.stat().st_size)
    # 临时文件与目标位于同一文件系统。硬链接发布具有原子性且不会覆盖。
    import os
    import tempfile
    with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".partial", delete=False) as out:
        tmp = Path(out.name)
    try:
        with source.open("rb") as inp, tmp.open("wb") as out:
            write_gguf(inp, out, src, plan)
        digest = sha256(tmp)
        try:
            os.link(tmp, target)
        except FileExistsError:
            if sha256(target) != digest:
                raise FileExistsError(f"已有不同的 GGUF：{target}") from None
        publish(target.with_suffix(target.suffix + ".sha256"),
                f"{digest}  {target.name}\n".encode("utf-8"))
        return digest
    finally:
        tmp.unlink(missing_ok=True)


def signature(modelfile):
    """show 输出的参数顺序可能变化。多行许可保留原文。"""
    body, sep, license_text = modelfile.partition('\nLICENSE ')
    return (sorted(line for line in body.splitlines() if line and not line.startswith("#")),
            (sep + license_text).replace("\r\n", "\n").strip())


def model_tags(name):
    root, _, tag = name.partition(":")
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]*(?::[a-z0-9][a-z0-9._-]*)?", name) or tag == "9b-24k":
        raise ValueError("请使用新的模型名，可带标签；9b-24k 是上下文别名")
    return root + ":" + (tag or "q4"), root + ":9b-24k"


def main():
    import argparse
    import os
    import subprocess
    import tempfile
    from urllib import error, request

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gguf", type=Path, help="上游合并并量化后的 GGUF")
    parser.add_argument("name", help="新的模型名，如 shenru-ft-v1-fixed 或 shenru-ft-v1-fixed:q4")
    parser.add_argument("--host", default=os.environ.get("OLLAMA_HOST", "127.0.0.1:11434"),
                        help="本机 Ollama 地址，仅调用版本、show 和 create")
    args = parser.parse_args()
    base_tag, long_tag = model_tags(args.name)
    source = args.gguf.resolve(strict=True)
    target = source.with_name(source.stem + "-ollama.gguf")
    host = args.host.rstrip("/")
    if "://" not in host:
        host = "http://" + host
    client = request.build_opener(request.ProxyHandler({}))

    def api(path, data=None):
        body = json.dumps(data).encode() if data is not None else None
        req = request.Request(host + path, data=body, headers={"Content-Type": "application/json"})
        with client.open(req, timeout=60) as response:
            return json.load(response)

    def show(name):
        try:
            return api("/api/show", {"model": name})["modelfile"]
        except error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise

    if api("/api/version")["version"] != "0.34.3":
        raise ValueError("版本有变化，请先核对 Qwen3.5 的转换与推理实现")
    official = show("qwen3.5:9b-q4_K_M")
    baseline = show("shenru-nexent-qwen35:9b-24k")
    if not official or not baseline:
        raise ValueError("需要本机的官方 9B 模型和 24k 参照别名")
    from_lines = [line[5:] for line in official.splitlines() if line.startswith("FROM ")]
    references = [Path(p) for p in from_lines if
                  value(Header.read(p).meta["general.architecture"]) == "qwen35"]
    if len(references) != 1:
        raise ValueError("无法唯一定位官方文本模型层")
    reference, = references
    if value(Header.read(source).meta["general.file_type"]) != 15:
        raise ValueError("需要 Q4_K_M 输入")
    digest = convert(source, reference, target)
    print(f"{target}\nSHA-256 {digest}", flush=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        config = Path(tmp) / "Modelfile"
        for tag, donor in [(base_tag, official), (long_tag, baseline)]:
            old = "FROM " + str(reference)
            if donor.splitlines().count(old) != 1:
                raise ValueError("参照模型缺少预期的文本层")
            blob = reference.with_name("sha256-" + digest)
            expected = donor.replace(old + "\n", "FROM " + str(blob) + "\n")
            existing = show(tag)
            if existing is None:
                config.write_bytes(donor.replace(old + "\n", 'FROM "' + target.as_posix() + '"\n').encode())
                subprocess.run(["ollama", "create", tag, "-f", str(config)], check=True,
                               env={**os.environ, "OLLAMA_HOST": host})
                existing = show(tag)
            if existing is None or signature(existing) != signature(expected):
                raise ValueError(f"{tag} 的模型层或配置与预期不符；请另选新名字")
            print(f"已核对 {tag}", flush=True)


if __name__ == "__main__":
    main()
