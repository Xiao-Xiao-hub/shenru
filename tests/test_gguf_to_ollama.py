import io
import struct

import pytest

from ops.finetune.gguf_to_ollama import Header, Tensor, model_tags, parts, signature, write_gguf


def test_split_and_write_whole_quantized_rows(tmp_path):
    # 每行一个 256 元素的量化块；用不同字节标记各行。
    qkv = Tensor("blk.0.attn_qkv_gate.weight", (256, 6), 14, 0)
    ba = Tensor("blk.0.ssm_beta_alpha.weight", (256, 4), 12, qkv.size)
    norm = Tensor("output_norm.weight", (1,), 0, qkv.size + ba.size)
    src = b"".join(bytes([i]) * 210 for i in range(6))
    src += b"".join(bytes([10+i]) * 144 for i in range(4)) + b"norm"
    plan = [p for t in (qkv, ba, norm) for p in parts(t, 1, 2, 2)]
    key = struct.pack("<II", 4, 42)
    dest = tmp_path / "result.gguf"
    with dest.open("wb") as f:
        write_gguf(io.BytesIO(src), f, Header({"x": key}, {}, 0, 32), plan)
    h = Header.read(dest)
    assert h.meta == {"x": key}
    assert [(t.name, t.shape, t.kind) for t in h.tensors.values()] == [
        ("blk.0.attn_qkv.weight", (256, 4), 14),
        ("blk.0.attn_gate.weight", (256, 2), 14),
        ("blk.0.ssm_beta.weight", (256, 2), 12),
        ("blk.0.ssm_alpha.weight", (256, 2), 12),
        ("output_norm.weight", (1,), 0),
    ]
    with dest.open("rb") as f:
        for actual, original in zip(h.tensors.values(), plan, strict=True):
            assert actual.offset % 32 == 0
            f.seek(h.start + actual.offset)
            assert f.read(actual.size) == src[original.offset:original.offset + original.size]


def test_reject_partial_rows_and_blocks():
    with pytest.raises(ValueError, match="行数"):
        parts(Tensor("blk.0.ssm_beta_alpha.weight", (256, 3), 12, 0), 1, 2, 2)
    with pytest.raises(ValueError, match="量化块"):
        parts(Tensor("blk.0.ssm_beta_alpha.weight", (128, 4), 12, 0), 1, 2, 2)


def test_retry_after_windows_license_newline_conversion():
    base = 'FROM model\nPARAMETER temperature 0\nLICENSE """\n第一行\n第二行\n"""'
    assert signature(base) == signature(base.replace("第一行\n", "第一行\r\n"))
    assert signature(base) != signature(base.replace("temperature 0", "temperature 1"))
    assert model_tags("demo") == ("demo:q4", "demo:9b-24k")
    assert model_tags("demo:q4_k_m") == ("demo:q4_k_m", "demo:9b-24k")
    with pytest.raises(ValueError):
        model_tags("demo:9b-24k")
