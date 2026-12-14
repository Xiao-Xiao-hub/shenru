"""用本机 Edge 或 Chrome 无头浏览器检查查看端并保存演示截图。"""
import argparse
from pathlib import Path
from urllib.parse import quote

from playwright.sync_api import sync_playwright


def main() -> None:
    parser = argparse.ArgumentParser(description="查看端截图与窄屏检查（先启动演示服务）")
    parser.add_argument("--base-url", default="http://127.0.0.1:8900")
    parser.add_argument("--output", type=Path, default=Path("docs/screenshots"))
    parser.add_argument("--channel", default="msedge", help="浏览器：msedge（Windows 默认）或 chrome")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    errors, outside = [], []
    with sync_playwright() as p:
        browser = p.chromium.launch(channel=args.channel, headless=True)
        page = browser.new_page(viewport={"width": 1440, "height": 1000}, color_scheme="light")
        page.on("pageerror", lambda exc: errors.append(str(exc)))
        page.on("request", lambda r: outside.append(r.url) if not r.url.startswith(args.base_url + "/") else None)

        def visit(path: str) -> None:
            response = page.goto(args.base_url + path)
            assert response and response.status == 200, path
            page.wait_for_load_state("networkidle")

        def capture(name: str) -> None:
            page.screenshot(path=str(args.output / f"viewer-{name}.png"), full_page=True)

        visit("/")
        capture("overview")
        visit("/job/DEMO-SEWAGE-GAS")
        assert page.locator(".finding[open]").filter(has_text="材料矛盾").count() == 1     # 问题项默认展开
        capture("job")
        anchor = page.locator(".finding[open] .anchor-popup").first
        if anchor.count():
            anchor.click()
            page.locator("#dialog-content blockquote").wait_for()
            page.get_by_role("button", name="关闭").click()
        page.emulate_media(media="print")
        page.evaluate("window.dispatchEvent(new Event('beforeprint'))")
        assert page.locator("details:not([open])").count() == 0
        page.evaluate("window.dispatchEvent(new Event('afterprint'))")
        page.emulate_media(media="screen")
        node = "/kg/node/" + quote("GB46768-2025#5.9.1", safe="")
        visit(node)
        capture("node")
        visit("/kg/node/OB.GB46768-2025.5.9.1.c")
        capture("obligation")
        visit("/changes")
        change = page.locator(".change-list a").first.get_attribute("href")
        visit(change)
        capture("change")
        visit("/violation")
        page.locator('[name="facts"]').fill("未对有限空间作业人员开展安全培训，未设置明显的安全警示标志。")
        page.locator('[name="date"]').fill("2026-06-03")
        page.locator('[name="industry"]').fill("轻工")
        page.get_by_role("button", name="生成认定建议").click()
        page.get_by_role("heading", name="认定建议").wait_for()
        capture("violation")
        paths = ["/", "/job/DEMO-SEWAGE-GAS", "/kg?q=" + quote("检测"), node,
                 "/changes", change, "/versions", "/versions/0/1", "/assets", "/asset/GB46768-2025", "/review", "/violation"]
        for width in (1440, 1280, 375):
            page.set_viewport_size({"width": width, "height": 960})
            for path in paths:
                visit(path)
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (width, path)
        page.emulate_media(color_scheme="dark")
        visit("/")
        assert not errors, errors
        assert not outside, outside
        browser.close()
    print("六张截图已生成；十二个页面在 1440 / 1280 / 375 宽度下无页面横向溢出；材料弹窗、打印展开和离线请求检查通过。")


if __name__ == "__main__":
    main()
