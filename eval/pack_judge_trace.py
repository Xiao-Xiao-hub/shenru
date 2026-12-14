"""为原 E5 评分器记录接口耗时与响应状态，不改变请求、超时、返回内容或评分逻辑。"""
import json
import os
import runpy
import time
import urllib.error
import urllib.request

original = urllib.request.urlopen


def log(message):
    for key in ("GLM_API_KEY", "DEEPSEEK_API_KEY"):
        value = os.environ.get(key)
        if value:
            message = message.replace(value, "[已隐藏]")
    print(time.strftime("%H:%M:%S"), message, flush=True)


class Response:
    def __init__(self, response, started):
        self.response, self.started = response, started

    def __enter__(self):
        self.response.__enter__()
        return self

    def __exit__(self, *args):
        return self.response.__exit__(*args)

    def read(self, *args):
        try:
            data = self.response.read(*args)
        except Exception as error:
            log(f"读取响应失败：{type(error).__name__}：{error}")
            raise
        try:
            obj = json.loads(data)
            choice = (obj.get("choices") or [{}])[0]
            message = choice.get("message") or {}
            log(json.dumps({"耗时秒": round(time.monotonic() - self.started, 1),
                            "结束原因": choice.get("finish_reason"),
                            "正文长度": len(message.get("content") or ""),
                            "错误": obj.get("error")}, ensure_ascii=False))
        except (ValueError, TypeError):
            log(f"响应不是 JSON，长度 {len(data)}")
        return data


def observed(*args, **kwargs):
    started = time.monotonic()
    log(f"开始评审接口请求，原评分器超时设置 {kwargs.get('timeout')} 秒")
    try:
        return Response(original(*args, **kwargs), started)
    except urllib.error.HTTPError as error:
        log(f"HTTP {error.code}：{error.read().decode('utf-8', errors='replace')[:1200]}")
        raise
    except Exception as error:
        log(f"{type(error).__name__}：{error}")
        raise


if __name__ == "__main__":
    urllib.request.urlopen = observed
    runpy.run_module("eval.e5_qa", run_name="__main__")
