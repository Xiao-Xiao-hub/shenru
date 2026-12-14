"""完全离线的中文证据查看端。"""
from __future__ import annotations

from datetime import date
from pathlib import Path
from urllib.parse import quote

from starlette.applications import Starlette
from starlette.exceptions import HTTPException
from starlette.responses import RedirectResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.templating import Jinja2Templates

from ..api import SEARCHABLE, Service
from . import labels as L
from .queries import GROUPS, Queries

ROOT = Path(__file__).parent
LABELS = L.LABELS
# 主导航：先是两类决策的入口，再是知识本身，最后是知识的更新。
NAV = [[("/", "作业核查")], [("/violation", "违法认定")], [("/kg", "知识图谱"), ("/assets", "资料")],
       [("/changes", "知识变更"), ("/review", "待确认知识"), ("/versions", "版本")]]
REVIEW_PAGE = 40


def url(kind: str, identifier: str, version: int | None = None) -> str:
    paths = {"node": "/kg/node/", "job": "/job/", "asset": "/asset/", "change": "/changes/"}
    return paths[kind] + quote(str(identifier), safe="") + (f"?version={version}" if version is not None else "")


def prop_cn(path: str, context: str | None = None) -> str:
    """差异表里的属性路径（如 props.value）→ 中文；“属性”这一层不必说出来。"""
    parts = [p for p in str(path).split(".") if p != "props"] or ["props"]
    return " · ".join(L.key_cn(p, context) for p in parts)


def create_app(service: Service, *, standalone: bool = False) -> Starlette:
    q = Queries(service)
    templates = Jinja2Templates(directory=ROOT / "templates")
    templates.env.trim_blocks = True
    templates.env.lstrip_blocks = True
    templates.env.filters.update(cn=L.cn, key_cn=L.key_cn, prop_cn=prop_cn, show=L.show, field=L.field_text,
                                 encoded=lambda s: quote(str(s), safe=""))
    jobs_url = "/jobs" if standalone else "/"
    nav = [[("/", "对话"), (jobs_url, "作业核查")], *NAV[1:]] if standalone else NAV
    templates.env.globals.update(url=url, nav=nav, standalone=standalone, jobs_url=jobs_url)

    def render(request, template: str, title: str, status: int = 200, section: str = jobs_url, **context):
        return templates.TemplateResponse(request=request, name=template + ".html",
                                          context={"title": title, "section": section, **context}, status_code=status)

    def required(value):
        if value is None or (isinstance(value, dict) and "错误" in value):
            raise HTTPException(404, "没有找到这条记录")
        return value

    def checked_date(value: str | None) -> str | None:
        if value:
            try:
                date.fromisoformat(value)
            except ValueError:
                raise HTTPException(400, "日期请填写为年-月-日")
        return value or None

    async def home(request):
        stats = service.kg_stats()
        return render(request, "home", "作业核查", stats=stats, jobs=q.jobs(), library=q.library(stats),
                      pending=service.pending_changes()["待确认"], groups=GROUPS)

    async def job(request):
        report = required(q.report(request.path_params["job_id"]))
        return render(request, "job", report["标题"], report=report)

    async def kg(request):
        query = request.query_params.get("q", "")
        day = checked_date(request.query_params.get("date"))
        kind = request.query_params.get("type", "")
        result = service.kg_search(query, day, [kind] if kind else None, limit=100)
        for n in result["结果"] + result.get("相关案例", []):
            if n["类型"] == "Threshold":
                n["名称"] = q.title(n["编号"])
                n["单位"] = L.THRESHOLD_UNITS.get(n.get("表"), "")
            elif n["类型"] == "Obligation" and n.get("条款"):
                n["条款号"] = q.clause_no(n["条款"])
        return render(request, "kg", "知识图谱", section="/kg", result=result, query=query, day=day or "", kind=kind,
                      types=SEARCHABLE, stats=service.kg_stats())

    async def node(request):
        identifier = request.path_params["node_id"]
        try:
            version = int(request.query_params["version"]) if "version" in request.query_params else None
        except ValueError:
            raise HTTPException(400, "图谱版本必须是整数")
        data = required(service.kg_node(identifier, version))
        citations = [q.citation(p["锚点"]) | {"引文": p["原文"]} for p in data["出处"]]
        quoted = {c.get("引文") for c in citations} | {c.get("原文") for c in citations}
        obj = service.store.get_node(identifier, version)
        return render(request, "node", q.node_title(obj), section="/kg", node=data, name=q.node_title(obj),
                      props=q.props_view(data, quoted), revisions=q.revisions(identifier),
                      near=q.neighbors(data, version), version=version, citations=citations)

    async def changes(request):
        return render(request, "changes", "知识变更", section="/changes", changes=q.changes())

    async def change(request):
        cs = required(q.change(request.path_params["id"]))
        if request.method == "POST":
            form = await request.form()
            reviewer = str(form.get("reviewer", "")).strip()
            if not reviewer:
                raise HTTPException(400, "请填写确认人姓名")
            if cs["status"] != "pending":
                raise HTTPException(409, "该变更已经处理，请勿重复提交")
            action = form.get("action")
            if action == "apply":
                raw_ev = str(form.get("expected_version", "")).strip()
                try:
                    ev = int(raw_ev) if raw_ev else None
                except ValueError:
                    raise HTTPException(400, "预览版本号必须是整数")
                pv_check = service.update_preview(cs["change_set_id"])
                if "错误" in pv_check:
                    raise HTTPException(400, pv_check["错误"])
                result = service.update_apply(cs["change_set_id"], reviewer, expected_version=ev if ev is not None else pv_check["基准图谱版本"])
            elif action == "reject":
                result = service.update_reject(cs["change_set_id"], reviewer, str(form.get("reason", "")))
            else:
                raise HTTPException(400, "请选择确认或驳回")
            if "错误" in result:
                raise HTTPException(400, result["错误"])
            return RedirectResponse(url("change", cs["change_set_id"]), status_code=303)
        preview = service.update_preview(cs["change_set_id"]) if cs["status"] == "pending" else None
        usable = bool(preview) and "错误" not in preview
        return render(request, "change", cs["summary"], section="/changes", change=cs, preview=preview,
                      impact=q.preview_view(preview) if usable else [],
                      unaffected=q.unaffected(preview) if usable else 0)

    async def versions(request):
        return render(request, "versions", "图谱版本", section="/versions", versions=service.kg_stats()["版本记录"])

    async def diff(request):
        a, b = request.path_params["a"], request.path_params["b"]
        if not 0 <= a <= b <= service.kg_stats()["图谱版本"]:
            raise HTTPException(400, "版本范围无效，请从较早版本比较到较新版本")
        return render(request, "diff", f"图谱第 {a} 版 → 第 {b} 版", section="/versions", a=a, b=b,
                      diff=q.diff_view(q.diff(a, b)))

    async def assets(request):
        return render(request, "assets", "资料目录", section="/assets", assets=q.assets())

    async def asset(request):
        data = required(q.asset(request.path_params["asset_id"]))
        return render(request, "asset", data["title"], section="/assets", asset=data)

    async def violation(request):
        form = await request.form() if request.method == "POST" else {}
        facts = str(form.get("facts", "")).strip()
        day = checked_date(str(form.get("date", "")))
        industry = str(form.get("industry", ""))
        result = None
        if request.method == "POST":
            if not facts:
                raise HTTPException(400, "请填写事实描述")
            result = service.violation_determine(facts, day, industry or None)
            result["文件"] = [q.document(d) for d in result["当时有效且适用的文件"]]
            for row in result["认定"]:
                row["条款引文"] = q.citation(row["违反的条款"]["锚点"])
                row["条款号"] = q.clause_no(row["违反的条款"]["锚点"])
                row["罚则引文"] = [q.citation(p["锚点"]) | {"依据来源": p["来源"], "名称": p["名称"]} for p in row["罚则"]]
                for case in row["相似案例"]:
                    n = service.store.get_node(case["案例"])
                    case["名称"] = n.label if n else case["案例"]
                    case["日期"] = n.props.get("date") if n else None
                    case["地区"] = n.props.get("region") if n else None
                    case["说明"] = q.readable(case["说明"])
        return render(request, "violation", "违法情形认定", section="/violation", result=result, facts=facts,
                      day=day or "", industry=industry)

    async def review(request):
        if request.method == "POST":
            form = await request.form()
            reviewer = str(form.get("reviewer", "")).strip()
            selections = form.getlist("selection")
            action = form.get("action")
            if not reviewer or not selections or action not in ("confirm", "reject"):
                raise HTTPException(400, "请填写确认人姓名、选择知识并指定确认或驳回")
            try:
                ops = q.review_ops(selections, "confirmed" if action == "confirm" else "rejected")
            except ValueError as exc:
                raise HTTPException(409, str(exc))
            cs = service.update_propose("网页人工确认", ("确认" if action == "confirm" else "驳回") + f" {len(ops)} 条候选知识", ops)
            result = service.update_apply(cs["变更集"], reviewer)
            if "错误" in result:
                raise HTTPException(400, result["错误"])
            return RedirectResponse(url("change", cs["变更集"]), status_code=303)
        rows = q.candidates()
        pages = max(1, -(-len(rows) // REVIEW_PAGE))
        try:
            page = min(max(int(request.query_params.get("page", 1)), 1), pages)
        except ValueError:
            raise HTTPException(400, "页码必须是整数")
        shown = q.with_sources(rows[(page - 1) * REVIEW_PAGE:page * REVIEW_PAGE])
        return render(request, "review", "待确认知识", section="/review", candidates=shown, total=len(rows),
                      page=page, pages=pages, first=(page - 1) * REVIEW_PAGE + 1)

    async def error(request, exc):
        return render(request, "error", "请求未完成", status=exc.status_code, section="", code=exc.status_code,
                      message=exc.detail)

    async def conversation(request):
        return render(request, "chat", "对话", section="/")

    routes = [Route(jobs_url, home), Route("/job/{job_id:path}", job), Route("/kg", kg),
              Route("/kg/node/{node_id:path}", node), Route("/changes", changes),
              Route("/changes/{id}", change, methods=["GET", "POST"]), Route("/versions", versions),
              Route("/versions/{a:int}/{b:int}", diff), Route("/assets", assets),
              Route("/asset/{asset_id:path}", asset), Route("/violation", violation, methods=["GET", "POST"]),
              Route("/review", review, methods=["GET", "POST"]),
              Mount("/static", StaticFiles(directory=ROOT / "static"), name="static")]
    if standalone:
        routes.insert(0, Route("/", conversation))
    return Starlette(routes=routes, exception_handlers={HTTPException: error})
