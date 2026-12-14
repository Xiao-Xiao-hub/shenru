"""原样运行 e5_qa，仅给 HTTP 429 增加共享退避；评分逻辑和参数不变。"""
from eval import e5_qa
from eval.e5_transport import urlopen


if __name__ == "__main__":
    e5_qa.urllib.request.urlopen = urlopen
    e5_qa.main()
