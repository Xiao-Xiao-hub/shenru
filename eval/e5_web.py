"""DeepSeek Search and Fetch tools for the E5 evaluation."""
import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

BASE_URL = "https://api.deepseek.com/v1/tools"
MAX_TEXT = 12000
MAX_SUMMARY = 2000
WEB_TOOLS = [
    {"name": "web_search", "description": "搜索网页，返回来源链接和摘要。", "parameters": {"type": "object", "properties": {"query": {"type": "string", "minLength": 1, "maxLength": 128}}, "required": ["query"]}},
    {"name": "web_open", "description": "读取网页并返回 Markdown 正文。", "parameters": {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}},
]


class WebTools:
    def __init__(self, key_env="DEEPSEEK_API_KEY", opener=None, sleep=None):
        self.key_env = key_env
        self.opener = opener or urlopen
        self.sleep = sleep or time.sleep

    def _post(self, endpoint, payload):
        key = os.environ.get(self.key_env)
        if not key:
            raise RuntimeError(f"缺少 API 密钥环境变量：{self.key_env}")
        request = Request(f"{BASE_URL}/{endpoint}", data=json.dumps(payload).encode("utf-8"), headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"}, method="POST")
        for attempt in range(3):
            try:
                with self.opener(request, timeout=30) as response:
                    data = json.loads(response.read())
                if not isinstance(data, dict):
                    raise ValueError("响应不是对象")
                return data
            except HTTPError as exc:
                if (exc.code in (408, 429) or 500 <= exc.code < 600) and attempt < 2:
                    self.sleep(0.5 * 2 ** attempt)
                    continue
                raise RuntimeError(f"DeepSeek {endpoint} 请求失败：HTTP {exc.code}") from None
            except (URLError, TimeoutError, OSError) as exc:
                if attempt < 2:
                    self.sleep(0.5 * 2 ** attempt)
                    continue
                raise RuntimeError(f"DeepSeek {endpoint} 网络请求失败：{type(exc).__name__}") from None
            except (ValueError, UnicodeDecodeError):
                raise RuntimeError(f"DeepSeek {endpoint} 返回了无效的 JSON") from None

    def search(self, query):
        if not isinstance(query, str) or not query.strip() or len(query) > 128:
            raise ValueError("搜索词须为 1 至 128 个字符，且不能全为空白")
        data = self._post("search", {"query": query, "count": 5, "need_content": False})
        try:
            results = data["results"]
            if not isinstance(results, list):
                raise ValueError
            mapped = []
            for item in results:
                summary = item["summary"]
                if not isinstance(summary, str) or not isinstance(item["title"], str) or not isinstance(item["url"], str):
                    raise ValueError
                mapped.append({"title": item["title"], "url": item["url"], "snippet": summary[:MAX_SUMMARY], "date": item.get("date"), "truncated": len(summary) > MAX_SUMMARY})
            return {"query": query, "backend": "deepseek_search", "results": mapped}
        except (KeyError, TypeError, ValueError):
            raise RuntimeError("DeepSeek 搜索返回了无效响应") from None

    def open(self, url):
        if not isinstance(url, str) or len(url) > 8192:
            raise ValueError("网址必须是长度不超过 8192 个字符的完整 HTTP 或 HTTPS 地址")
        try:
            parsed = urlsplit(url)
            if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname or parsed.username is not None or parsed.password is not None:
                raise ValueError
        except ValueError:
            raise ValueError("网址必须是完整的 HTTP 或 HTTPS 地址，且不能包含用户名或密码") from None
        data = self._post("fetch", {"url": url})
        title, content = data.get("title"), data.get("content")
        if not isinstance(title, str) or not isinstance(content, str):
            raise RuntimeError("DeepSeek 网页读取返回了无效响应")
        return {"url": url, "final_url": None, "title": title, "text": content[:MAX_TEXT], "truncated": len(content) > MAX_TEXT, "backend": "deepseek_fetch"}
