"""三组 MCP 服务：资产、图谱、决策。Nexent 通过 URL 接入（SSE 或 Streamable HTTP 均可）。

启动：python -m shenru.mcp.server --db data/shenru.db [--host 0.0.0.0] [--base-port 8901]
  资产  http://<host>:8901/sse  或  /mcp
  图谱  http://<host>:8902/sse  或  /mcp
  决策  http://<host>:8903/sse  或  /mcp
工具返回 JSON 文本（中文字段）。
"""
from __future__ import annotations

import argparse
import asyncio
import json
import time
from typing import Annotated, Any

import uvicorn
from mcp.server.fastmcp import FastMCP
from pydantic import Field
from starlette.applications import Starlette
from starlette.routing import Mount

from ..api import Service
from ..store import Store


def _j(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False)


class RepeatGuard:
    """同一个工具、同样的参数在短时间内被再次调用时，在结果最前面加一句提醒。

    小模型拿到结果后容易原样再调一次（实测 8–9B 模型会连调十次）。提醒放在结果最前面，是模型下一步最先读到的内容。
    会改动数据的工具（提交纠错）重复调用时直接返回上一次的结果，不重复生成变更。
    """

    def __init__(self, api: Service, window: float = 300.0) -> None:
        self.api = api
        self.window = window
        self.last: dict[str, tuple[float, int, str]] = {}

    def clear(self) -> None:
        self.last.clear()

    def run(self, tool: str, args: dict[str, Any], fn: Any, replay: bool = False,
            max_chars: int | None = None) -> str:
        ver = self.api.store.current_version()
        key = f"{ver}:{tool}:" + json.dumps(args, ensure_ascii=False, sort_keys=True)
        now = time.time()
        prev = self.last.get(key)
        if prev and now - prev[0] < self.window:
            note = self.api.next_step(f"这次调用和刚才的一次完全相同（第 {prev[1] + 1} 次），结果没有变化。不要再重复调用；请根据下面的结果继续下一步，或者直接作答。")
            body = prev[2] if replay else _j(fn())
            self.last[key] = (now, prev[1] + 1, body)
            obj = json.loads(body)
            result = _j({"注意": note, **obj} if isinstance(obj, dict) else {"注意": note, "结果": obj})
            return body if max_chars is not None and len(result) > max_chars else result
        body = _j(fn())
        self.last[key] = (now, 1, body)
        if len(self.last) > 500:
            for k in sorted(self.last, key=lambda k: self.last[k][0])[:250]:
                del self.last[k]
        return body


def build_servers(api: Service, host: str = "0.0.0.0") -> dict[str, FastMCP]:
    assets = FastMCP("shenru-assets", instructions="慎入·资产：行业资料的登记信息与原文定位。", host=host)
    kg = FastMCP("shenru-kg", instructions="慎入·图谱：有限空间作业的义务、条款、阈值、案例及其关系。", host=host)
    decision = FastMCP("shenru-decision", instructions="慎入·决策：作业材料核查、结论解释、知识更新与反馈。", host=host)
    guard = RepeatGuard(api)

    # ---------------- 资产 ----------------
    @assets.tool()
    def cite(anchor_id: str) -> str:
        """取一个锚点的完整原文、所属文件、文号、生效与失效日期。用法：cite(anchor_id="GB46768-2025#5.9.1")，必须写参数名 anchor_id。锚点从其他工具的结果里复制，不要自己编。"""
        return guard.run("cite", {"a": anchor_id}, lambda: api.cite(anchor_id))

    @assets.tool()
    def asset_list(kind: str = "") -> str:
        """列出已登记的资料（法规、标准、事故报告、处罚文书、作业材料等）。kind 留空列全部；可填 国家标准/规章/法律 等。"""
        rows = api.store.db.execute(
            "SELECT asset_id, kind, title, doc_no, effective_from, effective_to, status FROM assets"
            + (" WHERE kind = ?" if kind else "") + " ORDER BY kind, asset_id", [kind] if kind else []).fetchall()
        return _j({"资料": [dict(r) for r in rows]})

    @assets.tool()
    def job_submit(job_id: str, title: str, facts_yaml: str) -> str:
        """登记一次有限空间作业的材料事实（YAML 文本），之后才能用 job_check 核查。job_id 自拟，如 J-20260603-01。"""
        out = api.job_submit(job_id, title, facts_yaml)
        guard.clear()
        return _j(out)

    @assets.tool()
    def job_ingest_files(job_id: str, title: str, folder: str) -> str:
        """读取一个文件夹里的作业材料（审批表、气体检测记录、进入确认表等；docx、xlsx、PDF、拍照件），识别栏目并登记为一次作业，之后用 job_check 核查。job_id 自拟（如 J-20260603-01）；folder 是用户说的文件夹名（填错时返回里会列出可用的文件夹）。返回里“识别把握较低的栏目”和“读不出或互相矛盾的地方”要如实转告用户。"""
        out = api.job_ingest_files(job_id, title, folder)
        guard.clear()
        return _j(out)

    # ---------------- 图谱 ----------------
    @kg.tool()
    def regulation_lookup(
        question: str, date: str = "", industry: str = "",
        queries: Annotated[list[str], Field(min_length=1, max_length=4,
                            description="用法规用语写出各自需要原文支撑的检索点，每条一个。")] | None = None,
        budget: Annotated[int, Field(ge=2, description="返回 JSON 的字符上限，省略时为 8500。")] | None = None,
    ) -> str:
        """法规问答首选：把用户的问题原话交给它，一次返回作答所需的全部依据——当天有效的规定原文（含出处、有效期、等级）、违反后的罚则条文、数值界限、同一管理环节的其他要求、相关事故和处罚案例、文件的施行与适用范围。question 填用户问题原话；date 保留用户给出的原始日期精度（如 2022、2022-05 或 YYYY-MM-DD，不要把只知年月的补成 01 日），都没有就填空按今天；industry 可不填。拿到结果后逐条写全“作答要点”的“必须写”，“可以补充”按需选用，清单之外不写；保留原文比较词和罚则条件，不得为字数限制遗漏要点。queries 可填 1 至 4 条“要查什么”的短语，只补充对应依据；budget 是返回字符上限，默认 8500。"""
        limit = 8500 if budget is None else budget
        return guard.run("regulation_lookup", {"q": question, "d": date, "i": industry, "qs": queries, "b": limit},
                         lambda: api.regulation_lookup(question, date or None, industry or None, queries, limit),
                         max_chars=limit if queries is not None or budget is not None else None)

    @kg.tool()
    def kg_search(query: str, date: str = "", types: str = "", limit: int = 8) -> str:
        """按关键词检索图谱节点，拿到节点编号（纠错、看节点详情前用它）。date（YYYY-MM-DD）给定时只返回当天有效的；types 可填 Obligation,Clause,Threshold,Incident,PenaltyCase（逗号分隔）。问题里点了文件名或简称（13号令、GB 46768、安全生产法）时还返回“涉及的文件”（各版本施行、失效日期和适用范围）。一般的法规问答请用 regulation_lookup。"""
        return guard.run("kg_search", {"q": query, "d": date, "t": types, "l": limit}, lambda: api.kg_search(
            query, date or None, [t.strip() for t in types.split(",") if t.strip()] or None, limit))

    @kg.tool()
    def kg_node(node_id: str) -> str:
        """查看一个图谱节点的全部信息：属性、出处原文、有效期、相邻节点。用法：kg_node(node_id="编号")，编号来自 kg_search 的结果。"""
        return guard.run("kg_node", {"n": node_id}, lambda: api.kg_node(node_id))

    @kg.tool()
    def kg_path(src: str, dst: str, max_hops: int = 4) -> str:
        """找两个节点之间的关系路径（多跳推理用），例如从一条义务到另一份文件里对应的条款。"""
        return _j(api.kg_path(src, dst, max_hops))

    @kg.tool()
    def kg_stats() -> str:
        """图谱概况：当前版本、各类节点和关系的数量、版本记录。"""
        return _j(api.kg_stats())

    # ---------------- 决策 ----------------
    @decision.tool()
    def job_check(job_id: str, detail: str = "problems") -> str:
        """核查一次已登记的作业，返回结论（可作业/需补证/不得作业/无法判断）、一份可直接采用的“答复草稿”，以及逐条问题（要求、条款原文、材料里看到的事实、缺少的材料、限值、相似事故）。用法：job_check(job_id="编号", detail="problems")；只有用户要看全部项目时才用 detail="all"。"""
        return guard.run("job_check", {"j": job_id, "d": detail}, lambda: api.job_check_plain(job_id, detail))

    @decision.tool()
    def explain(job_id: str, obligation: str) -> str:
        """解释某次作业里一条核查结论的完整依据链：义务 → 条款原文 → 证据与材料位置 → 阈值 → 依赖项。obligation 用 job_check 明细里的“义务”编号。"""
        return guard.run("explain", {"j": job_id, "o": obligation}, lambda: api.explain(job_id, obligation))

    @decision.tool()
    def violation_determine(facts: str, date: str = "", industry: str = "") -> str:
        """违法情形认定：给一段检查发现或事故经过（facts，用用户原话）和行为日期（date，保留用户给出的年、年月或完整日期，缺省取事实中日期或系统当天），返回一份可直接采用的“答复草稿”，以及当时有效、被违反的条款原文，罚则整条原文，相似的历史处罚案例。industry 可填 冶金/有色/建材/机械/轻工/纺织/烟草/商贸/市政/建筑施工 等。"""
        return guard.run("violation_determine", {"f": facts, "d": date, "i": industry},
                         lambda: api.violation_determine_plain(facts, date or None, industry or None))

    @decision.tool()
    def feedback_submit(target: str, correction_json: str, by: str, note: str = "") -> str:
        """用户提出图谱纠错或企业内部设定调整时，提交为待确认变更并直接返回“影响预览”（不立即生效）。对阈值（Threshold）节点只能设置不宽于国家标准的企业报警设定值（如 {"props": {"enterprise_value": 5}} 或 {"props": {"value": 5}}），法定准入阈值保持不变，宽于法定底线会被拒绝。target 是节点编号（先用 kg_search 找）；by 填提出人。"""
        try:
            corr = json.loads(correction_json)
        except json.JSONDecodeError as e:
            return _j({"错误": f"correction_json 不是合法 JSON：{e}"})
        return guard.run("feedback_submit", {"t": target, "c": corr, "b": by, "n": note},
                         lambda: api.feedback_submit(target, corr, by, note), replay=True)

    @decision.tool()
    def pending_changes() -> str:
        """列出待确认的知识变更。"""
        return _j(api.pending_changes())

    @decision.tool()
    def update_preview(change_set_id: str) -> str:
        """预览一个待定变更确认后的影响：返回基准图谱版本、图谱变化、哪些结论要重算、哪些结论会改变。只是预览，不改动任何东西。请用户决定是否确认前先调用它。"""
        return guard.run("update_preview", {"c": change_set_id}, lambda: api.update_preview(change_set_id))

    @decision.tool()
    def update_apply(change_set_id: str, reviewer: str, expected_version: int = 0) -> str:
        """确认一个待定变更：校验预览绑定的图谱版本（expected_version > 0 时按指定版本核对，省略时按最近一次预览版本核对），图谱升版并只重算受影响的结论。只有用户明确同意后才能调用。"""
        out = api.update_apply(change_set_id, reviewer, expected_version=expected_version if expected_version > 0 else None)
        guard.clear()
        return _j(out)

    @decision.tool()
    def update_reject(change_set_id: str, reviewer: str, reason: str = "") -> str:
        """驳回一个待定变更。"""
        out = api.update_reject(change_set_id, reviewer, reason)
        guard.clear()
        return _j(out)

    return {"assets": assets, "kg": kg, "decision": decision}


def asgi_app(server: FastMCP) -> Starlette:
    """同一端口同时提供 SSE（/sse）和 Streamable HTTP（/mcp）。"""
    http = server.streamable_http_app()
    sse = server.sse_app()
    return Starlette(routes=[*http.routes, Mount("/", app=sse)], lifespan=http.router.lifespan_context)


FINISH_HINTS = {
    "": "",
    "nexent": " 作答时把完整回答写在 <final_answer> 和 </final_answer> 之间，这一轮不要再写 <code>；不要写 [[a1]] 这类引用标记，直接写文件名和条款号。",
}


async def serve(db: str, host: str, base_port: int, viewer_base: str | None, materials: str | None = None,
                finish_hint: str = "", embed: bool = True) -> None:
    api = Service(Store(db), viewer_base=viewer_base, materials_root=materials)
    api.finish_hint = FINISH_HINTS.get(finish_hint, finish_hint)
    if embed:
        from ..embed import open_index
        api.vectors = open_index(api.store)
    print("检索方式：" + ("关键词 + 向量融合" if api.vectors is not None else "关键词"
                      + ("（未找到向量模型或未安装 embed 依赖，已退回）" if embed else "")), flush=True)
    servers = build_servers(api, host)
    tasks = []
    for i, (name, srv) in enumerate(servers.items()):
        cfg = uvicorn.Config(asgi_app(srv), host=host, port=base_port + i, log_level="warning")
        print(f"慎入·{name}: http://{host}:{base_port + i}/sse  |  /mcp", flush=True)
        tasks.append(uvicorn.Server(cfg).serve())
    await asyncio.gather(*tasks)


def main() -> None:
    ap = argparse.ArgumentParser(description="慎入 MCP 服务")
    ap.add_argument("--db", default="data/shenru.db")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--base-port", type=int, default=8901)
    ap.add_argument("--viewer-base", default=None)
    ap.add_argument("--materials", default="data/jobs", help="作业材料文件夹的根目录（job_ingest_files 只读这下面的子文件夹）")
    ap.add_argument("--finish-hint", default="", help="附在工具结果“下一步”后面的收尾要求：nexent（回答写在 <final_answer> 标签里），或直接给一句话；默认不加")
    ap.add_argument("--no-embed", action="store_true", help="不用向量检索（默认：装了 embed 依赖且模型在本机就用）")
    a = ap.parse_args()
    asyncio.run(serve(a.db, a.host, a.base_port, a.viewer_base, a.materials, a.finish_hint, not a.no_embed))


if __name__ == "__main__":
    main()
