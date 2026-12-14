"""区分索取缺失个案记录与本可查询的一般法规问题。"""

from concurrent.futures import ThreadPoolExecutor

from .common import save
from .v2_grade import D, ask, read


def check(p):
    r = read(p)
    if r["category"] != "无答案或越界":
        return
    out = D / "真实越界" / p.name
    if out.exists():
        return
    v = ask(
        "v2越界归类",
        r["id"],
        """只核查问句本身，不受已有分类影响。是否必须取得该企业的原始签到记录、现场实测、特定人员身份或其他本库无从提供的现场事实才能作答？若最终问的是一般条款怎样规定、哪些主体符合、合同原则等，只要查法规能答，就应剔除，即使本轮没有检索到该条款。独立合规子问与个案事实混合、不能纯拒答也剔除。返回 JSON {"个案缺证":true或false,"理由":"一句话说明最终所问"}。""",
        {"问题": r["question"]},
        200,
    )
    save(out, {"id": r["id"], "passed": v.get("个案缺证") is True, "verdict": v})


if __name__ == "__main__":
    with ThreadPoolExecutor(max_workers=16) as ex:
        list(ex.map(check, (D / "trace").glob("V*.json")))
