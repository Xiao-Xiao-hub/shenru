"""第四轮 v2 评审入口：开发集只单评，报告集再加 Flash 双评。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from eval.e5_qa import score_iter4_v2


def score_group(gold: list[dict[str, Any]], rows: list[dict[str, Any]] | dict[str, dict[str, Any]],
                store: Any, dest: Path, workers: int, source: Path | None = None,
                *, dual: bool | None = None) -> dict[str, dict[str, Any]]:
    """评审一组完整回答。

    ``rows`` 可为 answers.jsonl 读出的行列表或 ``id -> 行`` 字典。原口径由独立
    ``primary`` 动作处理，不能隐式混入 v2；只有报告题传入 ``dual=True``。保留
    ``source`` 和未指定 ``dual`` 的旧调用方式（后者仍运行完整 v2 双评）。
    """
    answers = rows if isinstance(rows, dict) else {row["id"]: row for row in rows}
    if len(answers) != (len(rows) if isinstance(rows, list) else len(answers)):
        raise ValueError("回答中存在重复题号，拒绝缩小分母")
    del source
    return score_iter4_v2(gold, answers, store, Path(dest), workers, dual=True if dual is None else dual)
