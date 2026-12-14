"""对 HTTP 429 使用进程内共享冷却窗口，保持请求内容不变。"""
import threading
import time
from urllib.error import HTTPError
from urllib.request import urlopen as original_urlopen

_lock = threading.Lock()
_until = 0.0


def urlopen(request, *args, **kwargs):
    global _until
    # GLM 默认思考的实测评分请求超过原脚本的 120 秒；仅延长网络等待。
    kwargs["timeout"] = max(600, kwargs.get("timeout", 600))
    for attempt in range(4):
        with _lock:
            delay = max(0.0, _until - time.monotonic())
        if delay:
            time.sleep(delay)
        try:
            return original_urlopen(request, *args, **kwargs)
        except HTTPError as exc:
            if exc.code != 429 or attempt == 3:
                raise
            retry = exc.headers.get("Retry-After") if exc.headers else None
            try:
                seconds = max(60.0, float(retry or 0))
            except ValueError:
                seconds = 60.0
            with _lock:
                _until = max(_until, time.monotonic() + seconds)
            print(f"接口限流，冷却 {seconds:.0f} 秒后重试（{attempt + 1}/3）。", flush=True)
