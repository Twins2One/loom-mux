# -*- coding: utf-8 -*-
"""把 vendor/parts/*.pNN 拼回原件（CI 检出后、PyInstaller 前跑；本地幂等可跳）。

背景：GitHub 单文件 100 MB 线＋本机上行实测 450 KB/s、单连接约 2 分钟被掐
⇒ 大件拆 ≤48 MB parts 入仓，原件不入仓、构建前拼回。先生 2026-12-20 裁：
推送默认走不受运营商静默丢包影响的短路分笔路。
"""
import glob
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))  # loom-release
PARTS = os.path.join(ROOT, "vendor", "parts")
MAP = {
    "whisper/model.bin": "vendor-whisper-model.bin",
    "embed/model.onnx": "vendor-embed-model.onnx",
    "ffmpeg/ffmpeg.exe": "vendor-ffmpeg-ffmpeg.exe",
    "ffmpeg/ffprobe.exe": "vendor-ffmpeg-ffprobe.exe",
}


def main():
    made = 0
    for rel, prefix in MAP.items():
        dst = os.path.join(ROOT, "vendor", rel)
        ps = sorted(glob.glob(os.path.join(PARTS, prefix + ".p*")))
        if not ps:
            if os.path.exists(dst):
                continue
            raise SystemExit("!! parts 缺：%s（glob %s*.p* 空）" % (rel, prefix))
        want = sum(os.path.getsize(p) for p in ps)
        if os.path.exists(dst) and os.path.getsize(dst) == want:
            continue
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        with open(dst, "wb") as out:
            for p in ps:
                with open(p, "rb") as f:
                    while True:
                        b = f.read(1 << 22)
                        if not b:
                            break
                        out.write(b)
        made += 1
    print("reassembled=%d" % made)


main()