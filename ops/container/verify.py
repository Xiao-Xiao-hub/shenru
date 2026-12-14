"""在断网容器中运行原仓库命令，结果写到挂载的 /app/eval/results。"""
import json
import platform
import subprocess
import sys
import time
from pathlib import Path

RESULTS = Path("/app/eval/results")
COMMANDS = {
    "pytest": ["pytest", "-q"],
    "ocr": ["pytest", "-q", "-m", "ocr", "-s"],
    "e1": ["python", "-m", "eval.e1_violation", "--split", "2025-01-01"],
    "e2": ["python", "-m", "eval.e2_incidents"],
    "e3": ["python", "-m", "eval.e3_files", "--n", "60"],
    "e4": ["python", "-m", "eval.e4_evolution"],
    "vector": ["python", "ops/container/vector.py"],
}


def main():
    interfaces = sorted(p.name for p in Path("/sys/class/net").iterdir())
    if interfaces != ["lo"]:
        sys.exit(f"验证需要 --network none，容器内发现网络接口 {interfaces}")
    summary = {
        "架构": platform.machine(),
        "系统": platform.freedesktop_os_release()["PRETTY_NAME"],
        "Python": platform.python_version(),
        "网络接口": interfaces,
        "运行": {},
    }
    items = sys.argv[1:] or list(COMMANDS)
    for key in items:
        command = COMMANDS[key]
        print(f"开始 {key}", flush=True)
        start = time.perf_counter()
        suffix = "jsonl" if key == "vector" else "log"
        with (RESULTS / f"{key}.{suffix}").open("w", encoding="utf-8") as log:
            if key == "vector":
                with (RESULTS / "vector.log").open("w", encoding="utf-8") as errors:
                    result = subprocess.run(command, stdout=log, stderr=errors)
            else:
                result = subprocess.run(command, stdout=log, stderr=subprocess.STDOUT)
        summary["运行"][key] = {"命令": command, "退出码": result.returncode, "秒": round(time.perf_counter() - start, 3)}
        print(key, summary["运行"][key], flush=True)
    peak = Path("/sys/fs/cgroup/memory.peak")
    if peak.is_file():
        summary["容器峰值内存字节"] = int(peak.read_text())
    (RESULTS / "环境与耗时.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    return int(any(run["退出码"] for run in summary["运行"].values()))


if __name__ == "__main__":
    sys.exit(main())
