"""独立实验。按字节缓存相同图片的 OCR，每套材料仍单独执行原 E3 核查。"""
import argparse
from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from unittest.mock import patch

import cv2
import numpy as np
from PIL import Image
from eval import e3_check
from eval.e3_defects import make_case, sample_cases
from shenru.assets import scan
from shenru.assets.jobparse import parse_job_dir
from shenru.assets.render import render_job


def prepare_images(base, cases, poor_ids):
    # 同一字节序列只处理一次。对照组读取相同摘要对应的原图。
    src = base / "input"
    src.mkdir()
    for cid, (_, files, target) in cases.items():
        for path in files:
            if path.suffix != ".jpg":
                continue
            variants = [path.read_bytes()]
            if cid in poor_ids and path == target:
                variants.append(degrade(variants[0]))
            for data in variants:
                name = sha256(data).hexdigest() + ".jpg"
                if not (src / name).exists():
                    (src / name).write_bytes(data)
    runtime = "datamate-runtime"
    work = subprocess.check_output(["docker", "exec", runtime, "mktemp", "-d"], text=True).strip()
    script = Path(__file__).with_name("image_operators.py")
    subprocess.run(["docker", "cp", str(src), f"{runtime}:{work}/input"], check=True)
    subprocess.run(["docker", "cp", str(script), f"{runtime}:{work}/process.py"], check=True)
    subprocess.run(["docker", "exec", runtime, "python", f"{work}/process.py",
                    f"{work}/input", f"{work}/output"], check=True)
    subprocess.run(["docker", "cp", f"{runtime}:{work}/output", str(base / "output")], check=True)
    return base / "output"


def degrade(data):
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    h, w = img.shape[:2]
    src = np.float32([(0, 0), (w-1, 0), (w-1, h-1), (0, h-1)])
    dst = np.float32([(0.09*w, 0.03*h), (0.94*w, 0.08*h), (0.99*w, 0.97*h), (0.02*w, 0.92*h)])
    warped = cv2.warpPerspective(img, cv2.getPerspectiveTransform(src, dst), (w, h), borderValue=(75, 75, 75))
    shadow = 0.48 + 0.52 * np.linspace(0, 1, w)
    blurred = cv2.GaussianBlur((warped * shadow[None, :, None]).astype(np.uint8), (5, 5), 1.2)
    return cv2.imencode(".jpg", blurred, [cv2.IMWRITE_JPEG_QUALITY, 73])[1].tobytes()


def fields(tree, path=()):
    if isinstance(tree, dict) and "v" in tree and "a" in tree:
        yield ".".join(path), tree["v"]
    elif isinstance(tree, (dict, list)):
        for k, v in (tree.items() if isinstance(tree, dict) else enumerate(tree)):
            if k != "_issues":
                yield from fields(v, (*path, str(k)))


def evaluate(base):
    population = sample_cases()
    cohort = [next(c for c in population if not c["defects"]), *population[:9]]
    cases = {}
    for i, case in enumerate(cohort):
        cid = case["id"]
        facts, _ = make_case(case["defects"])
        files = render_job(facts, base / cid, cid, scan=True)
        photos = sorted(f for f in files if f.suffix == ".jpg")
        forms = [f for f in files if f.suffix != ".jpg" and any(
            key in f.name for key in ("审批表", "气体检测记录", "进入确认表"))]
        gold_dir = base / "参考字段" / cid
        gold_dir.mkdir(parents=True)
        for f in forms:
            shutil.copyfile(f, gold_dir / f.name)
        expected = {k: v for k, v in fields(parse_job_dir(gold_dir, cid)) if v is not None}
        # 四套各选一张计入字段评分的表单页，避免劣化不计分的告知牌。
        categories = ("审批表", "气体检测记录", "进入确认表", "审批表")
        candidates = [f for f in photos if categories[i % 4] in f.name]
        target = candidates[-1 if i == 3 else 0] if candidates else photos[0]
        cases[cid] = (expected, [f for f in files if f not in forms], target)

    output_images = prepare_images(base, cases, {c["id"] for c in cohort[:4]})
    read_image = scan.read_image

    @lru_cache(maxsize=128)
    def recognize(data):
        return read_image(Image.open(BytesIO(data)))

    result = {}
    for poor in (False, True):
        subset = cohort[:4] if poor else cohort
        for enhanced in (False, True):
            name = ("加重模拟" if poor else "常规模拟") + ("有预处理" if enhanced else "无预处理")
            scores = []

            def parse(cid, facts, store):
                expected, files, target = cases[cid]
                dest = base / name / cid
                dest.mkdir(parents=True)
                photo_only = base / "字段读数" / name / cid
                photo_only.mkdir(parents=True)
                images = []
                for path in files:
                    if path.suffix != ".jpg":
                        shutil.copyfile(path, dest / path.name)
                        continue
                    data = path.read_bytes()
                    if poor and path == target:
                        data = degrade(data)
                    output = data
                    if enhanced and (not poor or path == target):
                        output = (output_images / (sha256(data).hexdigest() + ".jpg")).read_bytes()
                    images.append({"文件": path.name, "输入摘要": sha256(data).hexdigest(),
                                   "输入尺寸": Image.open(BytesIO(data)).size,
                                   "输出尺寸": Image.open(BytesIO(output)).size})
                    (dest / path.name).write_bytes(output)
                    (photo_only / path.name).hardlink_to(dest / path.name)
                with patch.object(scan, "read_image", lambda p: deepcopy(recognize(p.read_bytes()))):
                    parsed = parse_job_dir(dest, cid, store=store)
                    actual = dict(fields(parse_job_dir(photo_only, cid)))
                wrong = [k for k, v in expected.items() if actual.get(k) != v]
                scores.append({"材料包": cid, "模拟劣化图片": target.name if poor else None,
                               "图片": images, "字段数": len(expected), "错误或缺失": wrong})
                return parsed

            # 固定配对样本，只替换抽样入口。埋缺陷、状态、结论与 P/R 仍由 E3 产生。
            with patch.object(e3_check, "sample_cases", return_value=subset):
                metrics = e3_check.run(len(subset), transform=parse)
            total = sum(x["字段数"] for x in scores)
            correct = total - sum(len(x["错误或缺失"]) for x in scores)
            result[name] = {"正确字段": correct, "字段总数": total, "字段准确率": correct/total,
                            "E3": metrics, "字段明细": scores}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    with TemporaryDirectory() as directory:
        result = evaluate(Path(directory))
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
