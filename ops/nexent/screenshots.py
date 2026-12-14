"""使用独立无头 Chromium 会话保存 Nexent 真实页面及已完成对话的截图。"""
from __future__ import annotations

import argparse
import json
import os
import re
from pathlib import Path

from playwright.sync_api import sync_playwright

try:
    from setup import DEFAULT_ENV, ROOT, load_env
except ImportError:
    ROOT = Path(__file__).resolve().parents[2]
    DEFAULT_ENV = ROOT / "secrets/nexent.env"

    def load_env(path: Path) -> dict[str, str]:
        values: dict[str, str] = {}
        if path.exists():
            for line in path.read_text(encoding="utf-8-sig").splitlines():
                if "=" in line and not line.lstrip().startswith("#"):
                    k, v = line.split("=", 1)
                    values[k.strip()] = v.strip().strip('"').strip("'")
        return values | dict(os.environ)


def redact_dom(page, email: str) -> None:
    if not email:
        return
    page.evaluate(
        """email => {
          const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
          const nodes = [];
          while (walker.nextNode()) nodes.push(walker.currentNode);
          for (const node of nodes) {
            if (node.nodeValue && node.nodeValue.includes(email)) {
              node.nodeValue = node.nodeValue.split(email).join('[租户管理员]');
            }
          }
        }""",
        email,
    )


def expand_steps(page) -> None:
    for button in page.get_by_role("button", name=re.compile(r"步骤|Reasoning|\d+ tool calls?")).all():
        if button.get_attribute("aria-expanded") == "false":
            try:
                button.click(timeout=1500)
            except Exception:  # noqa: BLE001
                pass


def collapse_reasoning(page) -> None:
    for button in page.get_by_role("button", name=re.compile(r"^Reasoning$")).all():
        if button.get_attribute("aria-expanded") != "false":
            try:
                button.click(timeout=1500)
            except Exception:  # noqa: BLE001
                pass


def reset_inner_scroll(page) -> None:
    page.evaluate(
        """() => {
          for (const element of document.querySelectorAll('*')) {
            const style = getComputedStyle(element);
            if ((style.overflowY === 'auto' || style.overflowY === 'scroll') &&
                element.scrollHeight > element.clientHeight + 20) {
              element.scrollTop = 0;
            }
          }
          window.scrollTo(0, 0);
        }"""
    )


def capture_conversations(page, base: str, output: Path, admin_email: str, specs: list[str]) -> list[dict]:
    receipts = []
    for spec in specs:
        parts = spec.split(":", 2)
        if len(parts) < 2:
            raise ValueError(f"--conversation 格式应为 <标签>:<会话ID>[:<预期关键字>]，收到：{spec}")
        label, conversation = parts[0].strip(), parts[1].strip()
        marker = parts[2].strip() if len(parts) == 3 else ""

        page.set_viewport_size({"width": 1600, "height": 1100})
        page.goto(base + f"/zh/newchat?conversation_id={conversation}", wait_until="domcontentloaded", timeout=120000)
        page.wait_for_timeout(9000)
        body = page.locator("body").inner_text()
        if marker and marker not in body:
            raise RuntimeError(f"会话 {conversation} 页面回读未见预期关键字：{marker}")

        collapse_reasoning(page)
        reset_inner_scroll(page)
        page.wait_for_timeout(600)
        redact_dom(page, admin_email)
        first_path = output / f"chat-{label}.png"
        page.screenshot(path=str(first_path), full_page=False)

        page.set_viewport_size({"width": 1600, "height": 12000})
        page.wait_for_timeout(1000)
        expand_steps(page)
        page.wait_for_timeout(1000)
        assistant = page.locator('[data-role="assistant"]').last
        full_height = 4800
        if assistant.count():
            box = assistant.bounding_box()
            if box:
                full_height = max(1100, min(10000, int(box["y"] + box["height"] + 200)))
                page.set_viewport_size({"width": 1600, "height": full_height})
                page.wait_for_timeout(500)
        redact_dom(page, admin_email)
        full_path = output / f"chat-{label}-full.png"
        page.screenshot(path=str(full_path), full_page=True)
        final_body = page.locator("body").inner_text()
        if marker and marker not in final_body:
            raise RuntimeError(f"会话 {conversation} 长图回读未见预期关键字：{marker}")
        print(f"会话截图已保存：{first_path.name}、{full_path.name}（会话 {conversation}）。", flush=True)
        receipts.append(
            {
                "label": label,
                "conversation_id": conversation,
                "marker": marker,
                "first_png": first_path.name,
                "full_png": full_path.name,
                "full_height": full_height,
            }
        )
    return receipts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--route", default="/zh/models")
    parser.add_argument("--name", default="models")
    parser.add_argument("--all", action="store_true")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "docs/screenshots")
    parser.add_argument(
        "--conversation",
        action="append",
        default=[],
        help="只读截取已完成会话：<标签>:<会话ID>[:<预期关键字>]，输出 chat-<标签>.png 与 chat-<标签>-full.png",
    )
    parser.add_argument("--env-file", type=Path, default=DEFAULT_ENV)
    args = parser.parse_args()
    env = load_env(args.env_file)
    base = env["SHENRU_NEXENT_WEB_URL"].rstrip("/")
    output = args.out_dir
    output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        installed = sorted(
            (Path(os.environ["LOCALAPPDATA"]) / "ms-playwright").glob(
                "chromium_headless_shell-*/chrome-headless-shell-win64/chrome-headless-shell.exe"
            )
        )
        executable = env.get("SHENRU_BROWSER_EXE") or (str(installed[-1]) if installed else None)
        browser = playwright.chromium.launch(headless=True, executable_path=executable)
        context = browser.new_context(viewport={"width": 1600, "height": 1100}, locale="zh-CN")
        response = context.request.post(
            base + "/api/user/signin",
            timeout=180000,
            data={"email": env["SHENRU_ADMIN_EMAIL"], "password": env["SHENRU_ADMIN_PASSWORD"]},
        )
        if response.status != 200:
            raise RuntimeError(f"截图会话登录失败：HTTP {response.status}")
        user = response.json()["data"]["user"]
        context.add_init_script(
            "localStorage.setItem('user_info', "
            + json.dumps(json.dumps({"id": user["id"], "email": user["email"], "role": user["role"]}))
            + ");"
        )
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))

        if args.conversation:
            capture_conversations(page, base, output, env["SHENRU_ADMIN_EMAIL"], args.conversation)
            browser.close()
            return

        routes = (
            [(args.name, args.route)]
            if not args.all
            else [
                ("models", "/zh/models"),
                ("mcp", "/zh/mcp-space?tab=mine"),
                ("skills", "/zh/skill-space?tab=mine"),
                ("knowledge", "/zh/knowledges"),
                ("agent", "/zh/agents/2"),
            ]
        )
        for name, route in routes:
            page.goto(base + route, wait_until="domcontentloaded", timeout=120000)
            page.wait_for_timeout(12000)
            if route.startswith("/zh/newchat"):
                page.set_viewport_size({"width": 1600, "height": 4800})
                page.wait_for_timeout(1500)
                expand_steps(page)
                page.wait_for_timeout(1000)
                assistant = page.locator('[data-role="assistant"]').last
                if assistant.count():
                    box = assistant.bounding_box()
                    if box:
                        page.set_viewport_size(
                            {"width": 1600, "height": max(1100, min(4800, int(box["y"] + box["height"] + 200)))}
                        )
                (output / f"nexent-{name}-buttons.json").write_text(
                    json.dumps(page.get_by_role("button").all_text_contents(), ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
            # 配置读取也作为真实回执核对，但不写入密钥字段。
            if name == "models":
                probe = context.request.get(base + "/api/config/load_config", timeout=30000)
                data = probe.json()
                safe = {
                    "status": probe.status,
                    "models": {
                        k: {x: v for x, v in row.items() if x in ("id", "name", "displayName")}
                        for k, row in data.get("config", {}).get("models", {}).items()
                    },
                }
                (output / "nexent-models-readback.json").write_text(
                    json.dumps(safe, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                page.reload(wait_until="domcontentloaded", timeout=120000)
                page.wait_for_timeout(5000)
            redact_dom(page, env["SHENRU_ADMIN_EMAIL"])
            page.screenshot(path=str(output / f"nexent-{name}.png"), full_page=True)
            text = page.locator("body").inner_text().replace(env["SHENRU_ADMIN_EMAIL"], "[租户管理员]")
            (output / f"nexent-{name}.txt").write_text(text, encoding="utf-8")
            print(f"截图已保存：nexent-{name}.png；最终路径 {page.url}。", flush=True)
            if name == "agent":
                page.get_by_text("工具管理", exact=True).scroll_into_view_if_needed()
                page.screenshot(path=str(output / "nexent-agent-tools.png"), full_page=True)
                page.get_by_text("模型与提示词", exact=True).scroll_into_view_if_needed()
                page.screenshot(path=str(output / "nexent-agent-prompt.png"), full_page=True)
            if name == "mcp":
                for service in ("shenru-assets", "shenru-kg", "shenru-decision"):
                    page.get_by_role("button", name=service, exact=True).first.click()
                    page.get_by_role("button", name="查看工具", exact=True).click()
                    page.wait_for_timeout(4000)
                    page.screenshot(path=str(output / f"nexent-mcp-{service}.png"), full_page=True)
                    (output / f"nexent-mcp-{service}.txt").write_text(
                        page.locator("body").inner_text(), encoding="utf-8"
                    )
                    page.keyboard.press("Escape")
                    page.goto(base + "/zh/mcp-space?tab=mine", wait_until="domcontentloaded")
                    page.wait_for_timeout(3000)
        (output / f"nexent-{args.name}-page-errors.json").write_text(
            json.dumps(errors, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        browser.close()


if __name__ == "__main__":
    main()
