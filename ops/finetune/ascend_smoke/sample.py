"""每 5 秒调用 npu-smi info 采样单卡整卡 HBM。"""
import csv
import re
import subprocess
import sys
import time
from datetime import datetime, timezone

with open(sys.argv[1], "x", buffering=1) as f:
    w = csv.writer(f, lineterminator="\n")
    w.writerow(["utc", "used_mb", "total_mb"])
    deadline = time.monotonic()
    while True:
        s = subprocess.check_output(["npu-smi", "info"], text=True, timeout=5)
        match = re.search(r"(\d+)\s*/\s*(32768)\s*\|", s)
        if not match:
            raise RuntimeError("无法读取 32 GB 卡的 HBM")
        w.writerow([datetime.now(timezone.utc).isoformat(), *match.groups()])
        f.flush()
        deadline += 5
        time.sleep(max(0, deadline-time.monotonic()))
