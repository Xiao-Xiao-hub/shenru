"""在 DataMate Runtime 中运行，按透视校正、去阴影、去噪的顺序处理 JPG。"""
from pathlib import Path
import sys

from ops.mapper.img_denoise.process import ImgDenoise
from ops.mapper.img_perspective_transformation.process import ImgPerspectiveTransformation
from ops.mapper.img_shadow_remove.process import ImgShadowRemove


def preprocess(data, filename, operators):
    sample = {"data": data, "fileName": filename, "fileType": "jpg"}
    for op in operators:
        sample = op.execute(sample)
    return sample["data"]


if __name__ == "__main__":
    src, dest = map(Path, sys.argv[1:])
    dest.mkdir(exist_ok=True)
    operators = [ImgPerspectiveTransformation(), ImgShadowRemove(), ImgDenoise()]
    for source in sorted(src.glob("*.jpg")):
        (dest / source.name).write_bytes(preprocess(source.read_bytes(), source.name, operators))
