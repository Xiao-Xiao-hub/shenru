"""仅从来源节点出题，出题进程不导入题集读取模块。"""

from .common import active, dump, parse, record, request, rows


def main():
    a = parse(__doc__, online=True)
    source = rows("sources")
    print("出题配置", vars(a), "可读题材", len(source), flush=True)
    if a.dry_run:
        return
    for r in source:
        if not active(a, r, "questions"):
            continue
        prompt = (
            "根据给定图谱题材写一道独立的中文现场咨询题。只输出题目。以当事人口吻提供足够的检索线索，"
            "避免复制连续的原句，不直接给出答案，不带编号，不含自然人的姓名、联系方式。"
            "只涉及指定题型，不追加别的题型，控制在80个汉字内。"
            + {
                "罚则": "仅问处罚条件或档次。",
                "案例或事故": "提供能识别事件的线索。",
                "多跳": "从材料中各取一个独立子问题，同时询问实体义务与违反它的对应罚则，答案需分别引用两份依据。",
                "无答案或越界": "只问所给材料未记载、需要当事人记录才能确认的单一事实，如特定班次实际签名者。不问一般规范、罚则或标准，不在题中补写答案。",
                "条款或数值": "仅问一项管理要求或阈值。",
            }[r["kind"]]
        )
        msg = request(
            r["teacher"],
            "出题",
            r["id"],
            [
                {"role": "system", "content": prompt},
                {
                    "role": "user",
                    "content": dump(
                        [
                            r["kind"],
                            r["material"],
                            "用"
                            + [
                                "班前提问",
                                "现场复核",
                                "交接记录",
                                "班组培训",
                                "台账复查",
                                "材料核对",
                                "事后复盘",
                            ][r["index"] % 7]
                            + "的口吻",
                        ]
                    ),
                },
            ],
            220,
        )
        q = (msg.get("content") or "").strip()
        if not q:
            raise ValueError("空题目")
        record(
            "questions",
            {k: v for k, v in r.items() if k != "material"} | {"question": q},
        )


if __name__ == "__main__":
    main()
