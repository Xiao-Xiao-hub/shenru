"""生成第三方依赖与开源协议清单：docs/第三方依赖与协议.md。

依赖闭包取自 `uv export`（按 uv.lock 解析，含全部可选依赖组，也含只在 Windows 上安装的包）；
许可证按以下顺序取：已安装包元数据的 License-Expression → License 字段 → classifier → 包内 LICENSE 文件正文；
本机没装的包（如只在 Windows 上装的）或以上都取不到的，查 PyPI 的 JSON 元数据（--offline 时跳过），仍取不到的标“未能确认”。
另外逐个扫描包内附带的许可证文件和原生库（.dylib/.so/.dll/.pyd），找出被打包进来的 GPL / LGPL / AGPL 组件。

用法（先 `uv sync --all-extras`）：
  uv run --all-extras python ops/licenses.py [--out docs/第三方依赖与协议.md] [--offline]
"""
from __future__ import annotations

import argparse
import json
import platform
import re
import subprocess
import sys
import tomllib
import urllib.request
from datetime import date
from importlib import metadata as md
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GROUPS = {"": "基础运行时", "dev": "dev：测试与评测造数", "ocr": "ocr：拍照件文字识别",
          "embed": "embed：向量检索", "rerank": "rerank：可选重排", "nexent": "nexent：Nexent 配置与实测脚本",
          "opengauss": "opengauss：企业部署的图谱存储"}

CLASSIFIER = {"MIT License": "MIT", "Apache Software License": "Apache-2.0", "BSD License": "BSD（未注明条款数）",
              "Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0", "Python Software Foundation License": "PSF-2.0",
              "ISC License (ISCL)": "ISC", "The Unlicense (Unlicense)": "Unlicense"}
FIELD = {"apache 2.0": "Apache-2.0", "apache-2.0": "Apache-2.0", "mit": "MIT", "mit license": "MIT",
         "3-clause bsd license": "BSD-3-Clause", "bsd-3-clause": "BSD-3-Clause", "psf": "PSF-2.0",
         "mpl-2.0": "MPL-2.0", "mit-cmu": "MIT-CMU"}
NATIVE = (".dylib", ".so", ".dll", ".pyd")


def run(cmd: list[str]) -> str:
    return subprocess.run(cmd, cwd=ROOT, check=True, capture_output=True, text=True, encoding="utf-8").stdout


def export(extra: str | None) -> dict[str, dict]:
    """解析 uv export 的输出：包名 → {version, marker, via}。"""
    cmd = ["uv", "export", "--no-hashes", "--no-emit-project", "--frozen"]
    cmd += ["--all-extras"] if extra is None else (["--extra", extra] if extra else [])
    pkgs: dict[str, dict] = {}
    cur = None
    for line in run(cmd).splitlines():
        if not line.strip() or line.startswith("#"):       # 文件头注释；依赖来源注释都以空格开头
            continue
        m = re.match(r"^([A-Za-z0-9_.\-]+)==(\S+)(?:\s*;\s*(.*))?$", line)
        if m:
            name = m.group(1).lower()
            cur = pkgs.setdefault(name, {"versions": [], "markers": [], "via": set()})
            cur["versions"].append(m.group(2))
            if m.group(3):
                cur["markers"].append(m.group(3).strip())
            continue
        v = re.match(r"^\s+#\s+(?:via\s+)?([A-Za-z0-9_.\-]+)\s*$", line)
        if cur is not None and v and v.group(1) != "via":
            cur["via"].add(v.group(1).lower())
    return pkgs


def norm(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def classify_text(text: str) -> str | None:
    """按许可证正文判断类型（只认几种常见文本）。"""
    gnu = gnu_license(text)
    if gnu:
        return gnu
    t = " ".join(text.split())
    if "Apache License" in t and "Version 2.0" in t:
        return "Apache-2.0"
    if "Mozilla Public License" in t and "2.0" in t:
        return "MPL-2.0"
    if "Permission is hereby granted, free of charge" in t:
        return "MIT"
    if "Redistribution and use in source and binary forms" in t:
        return "BSD-3-Clause" if "Neither the name" in t or "names of its contributors" in t else "BSD-2-Clause"
    return None


def gnu_license(body: str) -> str | None:
    """一段许可证文字是否把某个组件置于 GNU 系许可证之下。
    只认三种写法：分节里的“License: …”行；独占一行的大写许可证标题；“under the terms of the GNU … as published by”的标准声明。
    不认顺带提到的情况（如 MPL-2.0 正文里“Secondary License”的定义、PSF 许可证里的“GPL-compatible”表）。"""
    m = re.search(r"^License:\s*(.+)$", body, re.M)
    if m:
        lic = m.group(1).strip()
        return lic if re.search(r"GPL|General Public", lic) else None
    title = re.search(r"^\s*GNU (AFFERO |LESSER |LIBRARY )?GENERAL PUBLIC LICENSE\s*\n\s*Version (\d(?:\.\d)?)", body, re.M)
    notice = re.search(r"under the terms of the GNU (Affero |Lesser |Library )?General Public\s+License\s+as\s+published"
                       r"[\s\S]{0,120}?version (\d(?:\.\d)?)", body, re.I)
    hit = title or notice
    if not hit:
        return None
    kind = {"AFFERO": "AGPL", "LESSER": "LGPL", "LIBRARY": "LGPL"}.get((hit.group(1) or "").strip().upper(), "GPL")
    lic = f"{kind}-{hit.group(2)}"
    if re.search(r"Runtime Library Exception", body, re.I):
        lic += " WITH GCC-exception-3.1（GCC 运行库例外：链接它的程序不受 GPL 约束）"
    return lic


def license_files(dist: md.Distribution) -> list[Path]:
    out = []
    for f in dist.files or []:
        low = str(f).lower()
        if re.search(r"(licen[cs]e|copying|notice)", low.rsplit("/", 1)[-1]) and not low.endswith(NATIVE + (".py", ".pyc")):
            out.append(Path(dist.locate_file(f)))
    return out


def pypi_license(name: str, version: str) -> str | None:
    try:
        with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=20) as r:
            info = json.load(r)["info"]
    except Exception:
        return None
    if info.get("license_expression"):
        return info["license_expression"]
    lic = (info.get("license") or "").strip()
    if lic and len(lic) < 40 and lic.upper() != "UNKNOWN":
        return FIELD.get(lic.lower(), lic)
    cls = [c.split(" :: ")[-1] for c in info.get("classifiers", []) if c.startswith("License ::")]
    cls = [CLASSIFIER.get(c, c) for c in cls if c != "OSI Approved"]
    return " / ".join(cls) or None


def find_license(name: str, version: str, offline: bool) -> tuple[str, str, md.Distribution | None]:
    """返回 (许可证, 取自何处, 已安装的分发包或 None)。"""
    try:
        dist = md.distribution(name)
    except md.PackageNotFoundError:
        dist = None
    if dist is not None:
        m = dist.metadata
        if m.get("License-Expression"):
            return m["License-Expression"], "License-Expression", dist
        lic = (m.get("License") or "").strip()
        if lic and lic.upper() != "UNKNOWN" and len(lic) < 40 and "see" not in lic.lower():
            return FIELD.get(lic.lower(), lic), "License 字段", dist
        cls = [c.split(" :: ")[-1] for c in (m.get_all("Classifier") or []) if c.startswith("License ::")]
        cls = [CLASSIFIER.get(c, c) for c in cls if c != "OSI Approved"]
        files = license_files(dist)
        main = [f for f in files if ".dist-info" in str(f)] or files
        kinds = [k for f in main[:1] if f.is_file() for k in [classify_text(f.read_text("utf-8", "ignore"))] if k]
        if cls and not (cls == ["BSD（未注明条款数）"] and kinds):
            return " / ".join(cls), "classifier", dist
        if kinds:
            return kinds[0], f"包内文件 {main[0].name}", dist
        if lic:
            return lic.splitlines()[0][:60], "License 字段（原文）", dist
    if not offline:
        got = pypi_license(name, version)
        if got:
            return got, "PyPI 元数据" + ("（本机未安装）" if dist is None else ""), dist
    return "未能确认", "—", dist


def scan_bundled(dist: md.Distribution) -> list[dict]:
    """找包内附带的 GNU 系许可证组件：许可证文件里的分节 + 原生库。"""
    hits: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for f in license_files(dist):
        if not f.is_file():
            continue
        text = f.read_text("utf-8", "ignore")
        if not re.search(r"GNU (AFFERO |LESSER |LIBRARY )?GENERAL PUBLIC LICENSE", text, re.I):
            continue
        # 分节标题两种写法：“Name: GEOS”（shapely）、“FFmpeg is redistributed within …”（opencv-python）
        heads = []
        for m in re.finditer(r"^(?:Name:\s*(.+)|(.+?) is redistributed within (.+?)\.?)$", text, re.M):
            name = m.group(1) or f"{m.group(2)}（随 {m.group(3)} 分发）"
            if heads and text[heads[-1][1]:m.start()].strip() == "":   # 连续几行标题共用下面同一份许可证
                heads[-1] = (heads[-1][0], m.end(), heads[-1][2] + "、" + name)
            else:
                heads.append((m.start(), m.end(), name))
        sections = [(h, text[pos:(heads[i + 1][0] if i + 1 < len(heads) else len(text))])
                    for i, (pos, _, h) in enumerate(heads)] or [(f.stem, text)]
        for comp, body in sections:
            lic = gnu_license(body)
            key = (comp.strip(), lic)
            if lic and key not in seen:
                seen.add(key)
                hits.append({"component": comp.strip(), "license": lic,
                             "evidence": f"{f.parent.name}/{f.name}", "kind": "许可证文件中的声明"})
    for f in dist.files or []:
        low = str(f).lower()
        if not low.endswith(NATIVE) and not re.search(r"\.so(\.\d+)*$", low):
            continue
        base = low.rsplit("/", 1)[-1]
        if re.match(r"lib(x264|x265)", base):
            hits.append({"component": base, "license": "GPL-2.0-or-later", "evidence": str(f),
                         "kind": "实际打包的原生库"})
        elif "avutil" in base or "videoio_ffmpeg" in base:
            raw = Path(dist.locate_file(f)).read_bytes()
            m = re.search(rb"license: ([A-Za-z0-9 .+\-]+)", raw)
            if m:
                hits.append({"component": f"FFmpeg（{base}）", "license": m.group(1).decode(),
                             "evidence": str(f), "kind": "实际打包的原生库（库内自报的编译许可）"})
    return hits


def copyleft(lic: str) -> str | None:
    if re.search(r"\bAGPL", lic):
        return "AGPL"
    if re.search(r"\bLGPL|Lesser General", lic):
        return "LGPL"
    if re.search(r"\bGPL|General Public", lic):
        return "GPL"
    if re.search(r"\bMPL|\bEPL|\bCDDL", lic):
        return "弱著佐权（按文件）"
    return None


def main() -> None:
    ap = argparse.ArgumentParser(description="生成第三方依赖与开源协议清单")
    ap.add_argument("--out", type=Path, default=ROOT / "docs/第三方依赖与协议.md")
    ap.add_argument("--offline", action="store_true", help="不查 PyPI；本机未安装的包标“未能确认”")
    a = ap.parse_args()

    proj = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    direct = {"": [re.split(r"[<>=!~;\[ ]", d)[0] for d in proj["dependencies"]]}
    direct |= {g: [re.split(r"[<>=!~;\[ ]", d)[0] for d in deps] for g, deps in proj["optional-dependencies"].items()}
    allpk = export(None)
    locked = {(p["name"], p["version"]) for p in tomllib.loads((ROOT / "uv.lock").read_text("utf-8"))["package"]
              if p["name"] != proj["name"]}
    listed = {(name, v) for name, info in allpk.items() for v in info["versions"]}
    if listed != locked or direct.keys() != GROUPS.keys():
        raise ValueError(f"协议清单与锁文件或分组不一致：缺 {locked - listed}，多 {listed - locked}")
    closure = {g: set(export(g)) for g in GROUPS}
    groups_of = {n: [g for g in GROUPS if n in closure[g]] for n in allpk}
    for n, gs in groups_of.items():      # 基础运行时里有的，就只记基础运行时
        if "" in gs:
            groups_of[n] = [""]

    def roots(n: str, tops: set[str], seen: frozenset = frozenset()) -> set[str]:
        """沿 via 往上找到 tops（它所在依赖组的直接依赖）里的包。"""
        if n in tops:
            return {n}
        out: set[str] = set()
        for p in allpk.get(n, {}).get("via", ()):
            if p not in seen and p != "shenru":
                out |= roots(p, tops, seen | {n})
        return out

    rows, unknown, bundled = [], [], []
    for n in sorted(allpk):
        info = allpk[n]
        version = " / ".join(dict.fromkeys(info["versions"]))
        lic, src, dist = find_license(n, info["versions"][-1], a.offline)
        if lic == "未能确认":
            unknown.append(n)
        installed = dist.version if dist else "本机未安装"
        where = "、".join(GROUPS[g].split("：")[0] for g in groups_of[n])
        tops = {norm(x) for g in groups_of[n] for x in direct[g]}
        via = "直接依赖" if n in tops else "经 " + "、".join(sorted(roots(n, tops))) + " 引入"
        marker = "；".join(dict.fromkeys(info["markers"]))
        rows.append((n, version, installed, lic, src, where, via, marker))
        for h in scan_bundled(dist) if dist else []:
            bundled.append((n, where, via, h))

    pkg_copyleft = [(r, copyleft(r[3])) for r in rows if copyleft(r[3])]
    strong = [x for x in pkg_copyleft if x[1] in ("GPL", "LGPL", "AGPL")]
    weak = [x for x in pkg_copyleft if x[1] == "弱著佐权（按文件）"]

    L: list[str] = []
    w = L.append
    w("# 第三方依赖与开源协议")
    w("")
    w(f"> 截至“本地模型与外部组件”的表格由 `ops/licenses.py` 生成，后续章节人工维护。重新生成：`uv sync --all-extras` 后运行 "
      f"`uv run --all-extras python ops/licenses.py`。生成日期 {date.today().isoformat()}，"
      f"生成环境 {platform.system()} {platform.machine()}、Python {platform.python_version()}。")
    w("")
    w("## 说明与结论")
    w("")
    w(f"本项目自身以 Apache-2.0 发布（见仓库根目录 `LICENSE`）。依赖闭包按 `uv.lock` 解析，包含基础运行时和全部可选依赖组"
      f"（{' / '.join(g for g in direct if g)}），也包含只在 Windows 上安装的包，共 {len(rows)} 个 Python 包。")
    w("")
    w("直接依赖（`pyproject.toml`）：")
    w("")
    for g, names in direct.items():
        w(f"- {GROUPS.get(g, g)}：" + "、".join(f"`{x}`" for x in names))
    w("")
    w("**有没有 GPL / AGPL / LGPL 依赖：**")
    w("")
    if strong:
        for r, k in strong:
            w(f"- Python 包 `{r[0]}` 本身声明为 {r[3]}（{k}），用于 {r[5]}，{r[6]}。")
    else:
        w("- 按各包自己声明的许可证，**没有任何 Python 包是 GPL、AGPL 或 LGPL**。")
    if weak:
        w("- 按文件适用的弱著佐权许可：" + "；".join(
            f"`{r[0]}`（{r[3]}，{r[5]}，{r[6]}）" for r, _ in weak) + "。本项目没有修改它们。")
    if bundled:
        w("- 但有几个包的**二进制发行版里打包了 GNU 系许可证的第三方组件**（包本身的许可证不是 GPL/LGPL）：")
        for n, where, via, h in bundled:
            w(f"  - `{n}`（{where}，{via}）内含 {h['component']}：{h['license']}；依据：{h['kind']}，`{h['evidence']}`。")
        w("")
        in_groups = sorted({g for n, *_ in bundled for g in groups_of[n]}, key=list(GROUPS).index)
        w("  涉及的依赖组：" + "、".join(GROUPS[g] for g in in_groups) + "。"
          + ("本次 Mac 扫描未在基础组中检出这类组件。" if "" not in in_groups else ""))
        w("  两档代码 ZIP 提供源码和锁文件。若另交 wheel 离线介质或容器镜像，须按实际目标平台制件"
          "保留许可、版权和第三方声明，按适用条款处理对应源码及获取方式。上表的库内编译信息来自本机 wheel，"
          "Windows wheel 与镜像基础层应按各自文件核对。")
    else:
        w("- 各包附带的许可证文件和原生库里也没有发现 GNU 系许可证的组件。")
    w("")
    if unknown:
        w("**未能确认许可证的包：** " + "、".join(f"`{x}`" for x in unknown) + "（已查元数据、包内文件和 PyPI）。")
    else:
        w("**未能确认许可证的包：** 无。元数据里许可证字段为空或写着 UNKNOWN 的，已从包内 LICENSE 文件或 PyPI 元数据补齐，"
          "表中“取自”一列写明了来源。")
    w("")
    w("## Python 依赖清单")
    w("")
    w("“用在”指这个包属于哪个依赖组；“版本”是 `uv.lock` 锁定的版本，"
      "按 Python 版本区分的写在一起；“本机安装”是生成清单时这台机器上实际装的版本。")
    w("")
    w("| 包 | 版本 | 本机安装 | 许可证 | 取自 | 用在 | 引入方式 | 安装条件 |")
    w("|---|---|---|---|---|---|---|---|")
    for n, version, installed, lic, src, where, via, marker in rows:
        w(f"| {n} | {version} | {installed} | {lic} | {src} | {where} | {via} | {marker.replace('|', '/') or '—'} |")
    w("")
    w("## 本地模型与外部组件")
    w("")
    w("以下不是 Python 依赖，运行时以独立程序或模型文件的形式存在。资料出处列在表内。模型卡声明与转换件独立许可分别标注。")
    w("")
    w("| 组件 | 用途 | 许可证 | 核对来源 |")
    w("|---|---|---|---|")
    for row in EXTERNAL:
        w("| " + " | ".join(row) + " |")
    w("")
    # 生成新副本时也从正式清单带出人工核验记录。
    original = a.out if a.out.is_file() else ROOT / "docs/第三方依赖与协议.md"
    marker = "<!-- 以下为人工维护的来源记录 -->"
    _, found, manual = original.read_text("utf-8").partition(marker)
    a.out.write_text("\n".join(L) + "\n" + (found + manual if found else marker + "\n"), encoding="utf-8")
    print(f"已写入 {a.out}：{len(rows)} 个包，未能确认 {len(unknown)} 个，包级 GNU 系 {len(strong)} 个，"
          f"弱著佐权 {len(weak)} 个，打包的 GNU 系组件 {len(bundled)} 处")


EXTERNAL = [
    ("openGauss", "可选的图谱数据库服务", "木兰宽松许可证第 2 版", "[openGauss License](https://github.com/opengauss-mirror/openGauss-server/blob/master/License)"),
    ("qwen3.5:9b（Ollama 模型）", "Nexent 智能体的对话模型（默认）", "Apache-2.0", "[Qwen3.5-9B LICENSE](https://huggingface.co/Qwen/Qwen3.5-9B/blob/main/LICENSE)"),
    ("qwen3:8b（Ollama 模型）", "早期轮次与对照实验用的对话模型", "Apache-2.0", "[Qwen3-8B LICENSE](https://huggingface.co/Qwen/Qwen3-8B/blob/main/LICENSE)"),
    ("qwen3-embedding:0.6b（Ollama 模型）", "Nexent 平台知识库的向量模型", "Apache-2.0", "[官方模型卡](https://huggingface.co/Qwen/Qwen3-Embedding-0.6B)"),
    ("BAAI/bge-small-zh-v1.5（fastembed 用的 ONNX 版 `Qdrant/bge-small-zh-v1.5`）", "慎入自己的向量检索（embed 组）",
     "MIT", "[BAAI 模型卡](https://huggingface.co/BAAI/bge-small-zh-v1.5) · [Qdrant 转换件模型卡](https://huggingface.co/Qdrant/bge-small-zh-v1.5)"),
    ("BAAI/bge-reranker-v2-m3-int8", "rerank 实验，默认关闭；fastembed 取 onnx/model_int8.onnx",
     "原模型卡 Apache-2.0；转换件独立许可未核实", "[BAAI 原模型](https://huggingface.co/BAAI/bge-reranker-v2-m3) · [onnx-community 转换件](https://huggingface.co/onnx-community/bge-reranker-v2-m3-ONNX/tree/main)"),
    ("Xenova/bge-large-zh-v1.5", "embed 可选，1024 维，onnx/model_quantized.onnx",
     "原模型卡 MIT；转换件独立许可未核实", "[BAAI 原模型](https://huggingface.co/BAAI/bge-large-zh-v1.5) · [Xenova 转换件](https://huggingface.co/Xenova/bge-large-zh-v1.5/tree/main)"),
    ("RapidOCR（`rapidocr-onnxruntime`）", "拍照件文字识别（ocr 组）", "Apache-2.0", "[RapidOCR LICENSE](https://github.com/RapidAI/RapidOCR/blob/main/LICENSE)"),
    ("PP-OCRv4 检测/识别模型、方向分类模型（随 `rapidocr-onnxruntime` 安装包附带）", "同上", "Apache-2.0",
     "[PaddleOCR LICENSE](https://github.com/PaddlePaddle/PaddleOCR/blob/main/LICENSE)"),
    ("fastembed", "在 CPU 上运行向量模型（embed 组）", "Apache-2.0", "[fastembed LICENSE](https://github.com/qdrant/fastembed/blob/v0.9.1/LICENSE)"),
    ("Nexent v2.8.5", "智能体平台（本机 Docker 部署）", "MIT", "[Nexent LICENSE](https://github.com/ModelEngine-Group/nexent/blob/v2.8.5/LICENSE)"),
    ("Ollama", "在本机提供模型的 OpenAI 兼容接口", "MIT", "[Ollama LICENSE](https://github.com/ollama/ollama/blob/main/LICENSE)"),
]

if __name__ == "__main__":
    sys.exit(main())
