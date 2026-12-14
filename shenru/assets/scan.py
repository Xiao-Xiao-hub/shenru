"""Pillow 构造扫描件，RapidOCR 离线识别；坐标来自图像版面而非模板。"""
from __future__ import annotations

import math
import os
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .forms import Cell, Form, NOTICE, Table, cells


def _font(size: int) -> ImageFont.FreeTypeFont:
    candidates = [os.environ.get("SHENRU_FORM_FONT", ""), "C:/Windows/Fonts/msyh.ttc",
                  "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"]
    for path in candidates:
        if path and Path(path).is_file():
            return ImageFont.truetype(path, size)
    raise RuntimeError("未找到中文字体，请设置 SHENRU_FORM_FONT 为本机字体路径")


def _wrap(text: str, font: ImageFont.FreeTypeFont, width: int) -> list[str]:
    lines, current = [], ""
    for char in text:
        if char == "\n" or font.getlength(current + char) > width:
            lines.append(current)
            current = "" if char == "\n" else char
        else:
            current += char
    return [*lines, current]


def _draw_text(draw: ImageDraw.ImageDraw, xy: tuple[int, int], text: str,
               font: ImageFont.FreeTypeFont) -> None:
    x, y = xy
    for char in text:
        if char in "☑□":
            side = font.size - 4
            draw.rectangle((x + 1, y + 6, x + side, y + 5 + side), outline="black", width=2)
            if char == "☑":
                draw.line([(x + 5, y + 16), (x + 10, y + 23), (x + side - 2, y + 9)], fill="black", width=3)
            x += font.size
        else:
            draw.text((x, y), char, font=font, fill="black")
            x += font.getlength(char)


def render_scan(form: Form, out_dir: Path, *, angle: float = 0.7) -> list[Path]:
    """每张扫描图包含一个完整表格，标题与检测阶段保留；不带隐藏文字层。"""
    font, heading = _font(28), _font(40)
    outputs = []
    for seq, table in enumerate(form.tables, 1):
        n = max(map(len, table.rows))
        width, margin, padding, line_h = 1800, 60, 16, 42
        if n == 2:
            widths = [1080, 600] if "进入确认" in form.title else [1000, 680]
        elif n == 3 and table.rows[0][1].text in ("主要安全防护措施", "验收事项"):
            widths = [90, 1110, 480]
        else:
            # 日期列宽、序号列窄；按可见表头判断，不编码字段位置。
            weights = [0.4 if c.text == "序号" else 2.4 if "时间" in c.text else 1.1 for c in table.rows[0]]
            widths = [int((width - 2 * margin) * w / sum(weights)) for w in weights]
            widths[-1] += width - 2 * margin - sum(widths)
        wrapped = [[_wrap(c.text, font, widths[i] - 2 * padding) for i, c in enumerate(row)] for row in table.rows]
        heights = [max(map(len, row)) * line_h + 2 * padding for row in wrapped]
        image = Image.new("RGB", (width, 200 + sum(heights) + 100), "white")
        draw = ImageDraw.Draw(image)
        draw.text((margin, 35), form.title, font=heading, fill="black")
        draw.text((margin, 110), table.title, font=font, fill="black")
        y = 180
        for row, height in zip(wrapped, heights):
            x = margin
            for col, lines in enumerate(row):
                draw.rectangle((x, y, x + widths[col], y + height), outline="black", width=2)
                for line_num, line in enumerate(lines):
                    _draw_text(draw, (x + padding, y + padding + line_num * line_h), line, font)
                x += widths[col]
            y += height
        draw.text((margin, y + 30), NOTICE, font=_font(23), fill="#555555")
        image = image.rotate(angle if seq % 2 else -angle, resample=Image.Resampling.BICUBIC, expand=True, fillcolor="white")
        image = image.filter(ImageFilter.GaussianBlur(0.35))
        path = out_dir / f"{form.title}－扫描件{seq}.jpg"
        if path.exists():
            raise FileExistsError(f"保留已有材料，不能覆盖：{path}")
        image.save(path, quality=87, subsampling=2)
        outputs.append(path)
    return outputs


def render_board(out_dir: Path) -> Path:
    """使用附录 B 的栏目及提示文字，单位电话留空，不虚构企业资料。"""
    form = Form("有限空间作业安全风险告知牌", [Table("未经审批严禁进入！严禁盲目施救！", cells([
        ["危险性", "当心缺氧；当心中毒；当心爆炸"],
        ["作业环境气体浓度要求", "氧含量 19.5%VOL～23.5%VOL；可燃性气体≤10%LEL；硫化氢≤10 mg/m3（7 ppm）；一氧化碳≤30 mg/m3（25 ppm）；其他气体"],
        ["安全注意事项", "一、作业相关人员必须经专题安全培训考核合格方可参与作业。\n二、必须严格执行作业审批制度，未经审批严禁作业。\n三、必须设置监护人，监护人应全程监护，严禁离开作业现场或进入有限空间参与作业。\n四、必须在作业前做好安全隔离和清除置换。\n五、必须在作业前进行通风和气体检测，检测不合格严禁作业。\n六、作业人必须配备符合安全要求的个体防护装备方能开展作业。\n七、作业过程中必须持续通风和气体检测。\n八、必须做好应急准备，发现异常情况，应及时报警、科学处置，严禁盲目施救。"],
        ["报警急救电话", "119、120"], ["单位应急电话", "未填写"],
    ]))])
    return render_scan(form, out_dir, angle=-0.6)[0]


def _threads() -> int:
    try:
        return max(1, int(os.environ.get("SHENRU_OCR_THREADS", "1")))
    except ValueError:
        return 1


@lru_cache(maxsize=1)
def _engine():
    try:
        from rapidocr_onnxruntime import RapidOCR
    except ImportError as exc:
        raise RuntimeError("未安装本地 OCR，请运行 uv sync --extra ocr") from exc
    # 1.4.4 的 wheel 自带三个 ONNX 文件，运行时不下载模型。
    # 线程数默认 1（低资源、不抢占机器）；空闲机器上可用环境变量 SHENRU_OCR_THREADS 调大。
    n = _threads()
    return RapidOCR(intra_op_num_threads=n, inter_op_num_threads=1,
                    det_limit_side_len=1600, det_limit_type="max", max_side_len=6000)


def _runs(values) -> list[tuple[int, int]]:
    import numpy as np
    edges = np.diff(np.r_[False, values, False].astype(int))
    return list(zip(np.where(edges == 1)[0], np.where(edges == -1)[0]))


def _deskew(image):
    import cv2
    import numpy as np
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    lines = cv2.HoughLinesP(cv2.Canny(gray, 60, 180), 1, np.pi / 1800, 120,
                            minLineLength=image.shape[1] // 3, maxLineGap=20)
    angles = []
    if lines is not None:
        for x1, y1, x2, y2 in lines.reshape(-1, 4):
            angle = math.degrees(math.atan2(y2 - y1, x2 - x1))
            if abs(angle) < 3:
                angles.append(angle)
    angle = float(np.median(angles)) if angles else 0
    h, w = image.shape[:2]
    matrix = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1)
    return cv2.warpAffine(image, matrix, (w, h), borderValue=(255, 255, 255)), matrix


def _grid(image) -> list[tuple[list[int], list[int]]]:
    import cv2
    import numpy as np
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    binary = cv2.threshold(gray, 180, 255, cv2.THRESH_BINARY_INV)[1]
    horizontal = cv2.morphologyEx(binary, cv2.MORPH_OPEN, np.ones((1, max(50, image.shape[1] // 8)), np.uint8))
    vertical = cv2.morphologyEx(binary, cv2.MORPH_OPEN, np.ones((45, 1), np.uint8))
    contours, _ = cv2.findContours(horizontal | vertical, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    grids = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if w < image.shape[1] * 0.4 or h < 35:
            continue
        xs = [x + (a + b) // 2 for a, b in _runs((vertical[y:y+h, x:x+w] > 0).sum(axis=0) > h * 0.6)]
        ys = [y + (a + b) // 2 for a, b in _runs((horizontal[y:y+h, x:x+w] > 0).sum(axis=1) > w * 0.6)]
        if len(xs) >= 2 and len(ys) >= 2:
            grids.append((xs, ys))
    return sorted(grids, key=lambda g: g[1][0])


def _checkboxes(crop) -> list[tuple[int, int, int, int, str]]:
    import cv2
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    binary = cv2.threshold(gray, 155, 255, cv2.THRESH_BINARY_INV)[1]
    contours, _ = cv2.findContours(binary, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    result = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if not (16 <= w <= 42 and 16 <= h <= 42 and 0.82 < w / h < 1.18):
            continue
        # 四条边均有笔画，排除汉字“口、日”等文本轮廓的大多数候选。
        patch = binary[y:y+h, x:x+w] > 0
        if min(patch[:3].mean(axis=0).mean(), patch[-3:].mean(), patch[:, :3].mean(), patch[:, -3:].mean()) < 0.42:
            continue
        # 表意文字中的“日、国”也有方框；前方紧接其他文字时不是独立勾选框。
        if x >= 7 and (binary[y:y+h, x-7:x] > 0).mean() > 0.02:
            continue
        if any(abs(x - a) < 8 and abs(y - b) < 8 for a, b, *_ in result):
            continue
        ink = patch[5:-5, 5:-5].mean()
        result.append((x, y, w, h, "☑" if ink > 0.09 else "□"))
    return sorted(result, key=lambda b: (b[1] // 15, b[0]))


def _cell_parts(crop, allow_boxes: bool = True) -> tuple[list, list]:
    """先按像素拆行；框内笔画决定勾选，文字交给 OCR。"""
    import cv2
    import numpy as np
    boxes = _checkboxes(crop) if allow_boxes else []
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    lines = _runs((gray < 170).sum(axis=1) > 1)
    # 消除小的抗锯齿间断，同一文本行最多允许 4 像素空隙。
    merged = []
    for a, b in lines:
        if merged and a - merged[-1][1] <= 4:
            merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))
    pieces, tasks = [], []

    def add(part) -> None:
        if not part.size:
            return
        ink = (cv2.cvtColor(part, cv2.COLOR_BGR2GRAY) < 170).sum(axis=0)
        columns = np.flatnonzero(ink)
        if not len(columns):
            return
        left, right = max(0, columns[0] - 5), min(part.shape[1], columns[-1] + 6)
        tasks.append(part[:, left:right])
        pieces.append(("ocr", len(tasks) - 1))

    for top, bottom in merged:
        if bottom - top < 8:
            continue
        line_boxes = [b for b in boxes if top <= b[1] + b[3] / 2 <= bottom]
        cursor = 0
        for x, y, w, h, mark in sorted(line_boxes):
            if x > cursor + 5:
                add(crop[max(0, top-3):bottom+3, cursor:x-2])
            pieces.append(("mark", mark))
            cursor = x + w + 2
        add(crop[max(0, top-3):bottom+3, cursor:])
    return pieces, tasks


def _recognized(pieces: list, results: list) -> tuple[str, float]:
    texts, confidences = [], []
    for kind, value in pieces:
        if kind == "mark":
            texts.append(value)
            confidences.append(0.99)
        else:
            text, score = results[value][:2]
            texts.append(text)
            confidences.append(float(score))
    return "".join(texts), min(confidences, default=0.0)


def read_image(source: Path | Image.Image, page: int = 1) -> Form:
    """按实际表格线分单元格，输出原图坐标及 OCR 置信度。"""
    import cv2
    import numpy as np
    cv2.setNumThreads(_threads())
    engine = _engine()
    pil = source if isinstance(source, Image.Image) else Image.open(source)
    original = cv2.cvtColor(np.array(pil.convert("RGB")), cv2.COLOR_RGB2BGR)
    image, matrix = _deskew(original)
    inverse = cv2.invertAffineTransform(matrix)
    grids = _grid(image)
    tables, texts = [], []
    previous_bottom = 0
    for index, (xs, ys) in enumerate(grids, 1):
        heading = image[previous_bottom:max(previous_bottom + 1, ys[0] - 4)]
        found, _ = engine(heading, use_cls=False)
        titles = [item[1] for item in found or []]
        texts.extend(titles)
        rows, pending, tasks = [], [], []
        for row, (y1, y2) in enumerate(zip(ys, ys[1:]), 1):
            result = []
            for col, (x1, x2) in enumerate(zip(xs, xs[1:]), 1):
                crop = image[y1+5:y2-4, x1+5:x2-4]
                ncols = len(xs) - 1
                is_label = (ncols == 2 and col == 1) or (ncols == 3 and col <= 2)
                is_header = ncols > 2 and row == 1
                pieces, crops = _cell_parts(crop, allow_boxes=not (is_label or is_header))
                points = np.array([[x1, y1, 1], [x2, y1, 1], [x2, y2, 1], [x1, y2, 1]]) @ inverse.T
                cell = Cell("", {"page": page, "table": index, "row": row, "column": col,
                                 "bbox": points.round(2).tolist(), "coordinate_unit": "pixel"}, 0)
                pending.append((cell, pieces, len(tasks), len(crops), crop if is_header else None))
                tasks.extend(crops)
                result.append(cell)
            rows.append(result)
        recognized = engine.text_rec(tasks)[0] if tasks else []
        unit_headers, unit_tasks = [], []
        for cell, pieces, start, length, header_crop in pending:
            cell.text, confidence = _recognized(pieces, recognized[start:start+length])
            cell.confidence = min(confidence, 0.999999)
            # 先认列名；只有真正含单位选项的表头再判断框内笔画。
            if header_crop is not None and ("ppm" in cell.text.lower() or "mg/m" in cell.text.lower()):
                parts, crops = _cell_parts(header_crop)
                unit_headers.append((cell, parts, len(unit_tasks), len(crops)))
                unit_tasks.extend(crops)
        unit_results = engine.text_rec(unit_tasks)[0] if unit_tasks else []
        for cell, parts, start, length in unit_headers:
            cell.text, confidence = _recognized(parts, unit_results[start:start+length])
            cell.confidence = min(confidence, 0.999999)
        tables.append(Table(titles[-1] if titles else "", rows))
        previous_bottom = ys[-1] + 5
    if not grids:
        found, _ = engine(image, use_cls=False)
        rows = []
        for points, text, score in found or []:
            texts.append(text)
            if "：" in text or ":" in text:
                import re
                pair = re.split(r"[:：]", text, maxsplit=1)
                rows.append([Cell(t, {"page": page, "bbox": points}, min(float(score), 0.999999)) for t in pair])
        if rows:
            tables.append(Table("", rows))
    return Form(texts[0] if texts else "", tables, texts)
