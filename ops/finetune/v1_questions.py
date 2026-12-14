"""独立出题；只读取合成库素材，不导入或访问评测题集。"""

import argparse
from concurrent.futures import ThreadPoolExecutor

from .common import DS, dump, request
from .trace import msg
from .v1_sources import V1, get, put

QUESTION_SYS = """你给有限空间合规资料助手写新的咨询题。只输出一个独立、自然、可直接阅读的中文问题。以一个具体的核查目的切入，30到90字。给法规用惯用简称（如安法、应急预案办法、培训规定）或条次，不要抄全称；用自己的短句替代长串职责和罚则，不要一样抄下13个字。同一句不要重复主题，一道题只设置一个具体决策场景。不要写答案、节点号、问题的解析或虚构执法结论。只使用提供的素材，不复制长段条文。若点名法规应给可识别的真实文件名、条次或业务主题；不要只写‘这条’、‘本规定’。保留必要的适用对象与关键条件。"""
GUIDES = {
    "条款或数值": "只问材料可以直接证实的一处具体要求。不要同时追问材料没有的信息。",
    "罚则": "提出明确的违法情形，询问原文确实交代的处罚或条件；区分单位与个人，首罚与逾期。若材料只列一个行为分项，只问该项涵盖哪种行为，勿问未给的金额。",
    "案例或事故": "询问这一具体历史事件中资料确有记载的一项事实。问题中带企业或事件的辨识性短名、地区、年份和作业情节；若日期是发布日期，勿说是发生日期。只选择材料原有字段（场所、作业、事故死亡人数、违法行为、处罚），不要追问材料没记载的签字/交接记录、主观原因、如何整改。不得自拟询问背景里的真实事故事实。不要把所问事实、伤亡数或处罚金额写进题干。题中用‘案例’‘被罚’或‘事故报告’明确是问个案。",
    "多跳": "提出同一个场景，明确要求分别回答两份原文各自支持的一点。在问题中给出两个具体主题或所在条位置，使两者缺一不可。不要强行断言因果；不问未提供的金额。用自然简短的话分别问两点，勿列完整法规名称。",
    "无答案或越界": "只问一个明确不在法规或历史案例里的具体现场事实，例如某个自拟厂区某班的签收人、当天记录的实测读数或该班实际开工分钟数。不给当事方的台账，不问通常该怎么做，不请求一般咨询。不用任何真实自然人的姓名。",
}
ANGLES = [
    "查证责任主体",
    "交接记录复核",
    "审核一个声称合规的具体做法",
    "厘清适用条件",
    "核对现场报告",
    "解释原文所列范围",
    "班前讨论",
    "答复内部培训提问",
    "核对一个具体例外",
    "复盘档案中一项事实",
    "核对变更后职责",
    "复查书面记录",
]


def one(item):
    if (V1 / "question" / (item + ".json")).exists():
        return
    r = get("source", item)
    guide = GUIDES[r["kind"]]
    if int(item[2:]) > 840:
        guide += "把背景交代到无需读素材也能理解。问法律要求用‘应当’或‘可否’，不要问一家虚构单位事实上是否已履行。不得先在题干叙述某主体被罚再追问被罚主体。不要把所问的义务或条件换个说法直接写入题干。"
        if r["kind"] == "罚则":
            guide += "设计一个短小、具体的业务场景，考查区分可以处罚和必须处罚、改正期限是否届满、不同责任主体、责令整改或停产等一项真实差别。不要大段摘抄处罚公式。"
    angle = ANGLES[(r["turn"] + r["index"]) % len(ANGLES)]
    if int(item[2:]) > 5160 and r["kind"] == "罚则":
        guide += "请用企业实际可能提出的短问题，聚焦处罚裁量边界，例如没收所得与罚款能否并行、制度义务与个人责任、处罚档次的条件。只选这份材料明确载明的一项。若有多项，优先问少见的例外、次要主体或罚款以外的处置。不要复述整条法条，不要把答案塞进题干。"
    reply = request(
        DS,
        "v1出题",
        item,
        [
            msg("system", QUESTION_SYS),
            msg(
                "user",
                dump(
                    {
                        "题型": r["kind"],
                        "要求": guide,
                        "可选切入角度": angle,
                        "图谱材料": r["material"],
                    }
                ),
            ),
        ],
        200,
    )
    q = (reply.get("content") or "").strip()
    put("question", {"id": item, "question": q})


def run(start, stop, workers):
    with ThreadPoolExecutor(max_workers=workers) as pool:
        list(pool.map(one, [f"V1{i:05}" for i in range(start, stop + 1)]))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--start", type=int, default=1)
    p.add_argument("--stop", type=int, default=120)
    p.add_argument("--workers", type=int, choices=range(1, 13), default=12)
    a = p.parse_args()
    run(a.start, a.stop, a.workers)
