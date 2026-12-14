"""解压目录里的 Windows 启停入口，仅依赖包内 Python 标准库。"""
import ctypes as c
from ctypes import wintypes as w
import hashlib
import http.client
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parent
HOST = "127.0.0.1"
OLLAMA = f"{HOST}:11435"
JOB_NAME = "Local\\ShenRu-" + hashlib.sha256(os.path.normcase(str(ROOT)).encode()).hexdigest()
kernel = c.WinDLL("kernel32", use_last_error=True)


def api(name, result, *args):
    func = getattr(kernel, name)
    func.restype, func.argtypes = result, args
    return func


create_job = api("CreateJobObjectW", w.HANDLE, w.LPVOID, w.LPCWSTR)
open_job = api("OpenJobObjectW", w.HANDLE, w.DWORD, w.BOOL, w.LPCWSTR)
set_info = api("SetInformationJobObject", w.BOOL, w.HANDLE, c.c_int, w.LPVOID, w.DWORD)
assign = api("AssignProcessToJobObject", w.BOOL, w.HANDLE, w.HANDLE)
terminate = api("TerminateJobObject", w.BOOL, w.HANDLE, w.UINT)
close = api("CloseHandle", w.BOOL, w.HANDLE)


class Limits(c.Structure):
    """Windows x64 的 JOBOBJECT_EXTENDED_LIMIT_INFORMATION。"""
    _fields_ = [
        ("time_limits", c.c_int64 * 2), ("flags", w.DWORD),
        ("min_working_set", c.c_size_t), ("max_working_set", c.c_size_t),
        ("active_process_limit", w.DWORD), ("affinity", c.c_size_t),
        ("priority", w.DWORD), ("scheduling", w.DWORD),
        ("io_counters", c.c_uint64 * 6), ("memory_limits", c.c_size_t * 4),
    ]


def stop():
    job = open_job(0x0008, False, JOB_NAME)  # JOB_OBJECT_TERMINATE
    if not job:
        if c.get_last_error() == 2:
            print("本目录的慎入没有运行。")
            return
        raise c.WinError(c.get_last_error())
    try:
        if not terminate(job, 0):
            raise c.WinError(c.get_last_error())
    finally:
        close(job)
    print("已停止本目录的慎入。")


def available_port(port):
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        sock.bind((HOST, port))
        return sock.getsockname()[1]


def environment():
    # 不沿用系统 Ollama 的设置，模型、用户配置和临时文件均放在包内。
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("OLLAMA_", "SHENRU_", "PYTHON"))}
    home = ROOT / "runtime" / "profile"
    temp = home / "tmp"
    temp.mkdir(parents=True, exist_ok=True)
    env.update(
        USERPROFILE=str(home), HOME=str(home), TEMP=str(temp), TMP=str(temp),
        OLLAMA_HOST=OLLAMA, OLLAMA_MODELS=str(ROOT / "models" / "ollama"),
        OLLAMA_NO_CLOUD="1", OLLAMA_NOPRUNE="1", OLLAMA_NUM_PARALLEL="1",
        OLLAMA_CONTEXT_LENGTH="24576", OLLAMA_MAX_LOADED_MODELS="1",
        SHENRU_EMBED_CACHE=str(ROOT / "models" / "embed"), SHENRU_EMBED_OFFLINE="1",
        SHENRU_EMBED_MODEL_PATH=str(ROOT / "models" / "embed"),
        HF_HUB_OFFLINE="1", NO_PROXY="localhost,127.0.0.1",
    )
    return env


def check(processes):
    for name, proc in processes.items():
        if proc.poll() is not None:
            raise RuntimeError(f"{name} 意外退出，请查看 logs\\{name}.log。")


def wait_ready(processes, port, path):
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        check(processes)
        conn = http.client.HTTPConnection(HOST, port, timeout=2)
        try:
            conn.request("GET", path)
            if conn.getresponse().status == 200:
                check(processes)
                return
        except (OSError, http.client.HTTPException):
            pass
        finally:
            conn.close()
        time.sleep(0.35)
    raise RuntimeError(f"端口 {port} 等待就绪超时，请查看 logs 目录。")


def serve():
    # 先把自身放进作业，后续创建的服务及模型运行进程自动加入。
    job = open_job(0x0001, False, JOB_NAME)  # JOB_OBJECT_ASSIGN_PROCESS
    if not job or not assign(job, -1):  # GetCurrentProcess 伪句柄
        raise c.WinError(c.get_last_error())
    close(job)
    try:
        available_port(11435)
    except OSError as exc:
        raise RuntimeError("本机端口 11435 已被占用或不可用，慎入无法启动。") from exc
    env = environment()
    logs = ROOT / "logs"
    logs.mkdir(exist_ok=True)
    processes = {}

    def launch(name, command):
        with (logs / f"{name}.log").open("ab") as log:
            processes[name] = subprocess.Popen(
                command, cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
                stdout=log, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW,
            )

    print("正在启动包内 Ollama…", flush=True)
    launch("ollama", [ROOT / "runtime/ollama/ollama.exe", "serve"])
    wait_ready(processes, 11435, "/api/version")
    try:
        port = available_port(8910)
    except OSError:
        port = available_port(0)
    print("正在启动慎入网页…", flush=True)
    launch("app", [sys.executable, "-E", "-s", "-X", "utf8", "-m", "shenru.app",
                   "--db", "data/shenru.db", "--port", str(port),
                   "--llm-base", f"http://{OLLAMA}/v1", "--materials", "materials"])
    wait_ready(processes, port, "/")
    print(f"http://{HOST}:{port}/", flush=True)
    while True:
        check(processes)
        time.sleep(1)


def start():
    # 只有启动窗口持有作业句柄，窗口关闭时系统也会清理整棵进程树。
    # 从窗口打开的浏览器不加入作业。
    job = create_job(None, JOB_NAME)
    if not job:
        raise c.WinError(c.get_last_error())
    try:
        if c.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            raise RuntimeError("本目录的慎入已在运行，请查看原启动窗口。")
        limits = Limits(flags=0x2000)  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not set_info(job, 9, c.byref(limits), c.sizeof(limits)):
            raise c.WinError(c.get_last_error())
        worker = subprocess.Popen(
            [sys.executable, "-E", "-s", "-X", "utf8", __file__, "serve"],
            cwd=ROOT, stdout=subprocess.PIPE, encoding="utf-8",
        )
        for line in worker.stdout:
            print(line, end="", flush=True)
            if line.startswith(f"http://{HOST}:"):
                print("请保持此窗口打开。使用完毕后双击「停止慎入.bat」。", flush=True)
                if os.environ.get("SHENRU_NO_BROWSER") != "1":
                    try:
                        os.startfile(line.strip())
                    except OSError:
                        print("无法自动打开浏览器，请复制上方网址访问。")
        return worker.wait()
    finally:
        close(job)


if __name__ == "__main__":
    try:
        sys.exit({"start": start, "stop": stop, "serve": serve}[sys.argv[1]]())
    except KeyboardInterrupt:
        sys.exit(0)
    except (OSError, RuntimeError) as error:
        print(f"慎入启停失败：{error}", file=sys.stderr)
        sys.exit(1)
