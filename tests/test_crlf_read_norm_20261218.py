"""Row 11（22.7 ④ · 2026-12-18）：CRLF 读时归一、不改写落盘。

裁定原文（0.9.1 验收报告 §22.7 ④）：「盘上容平台换行（Win=CRLF），
四处读者一律 \\r\\n→\\n；立规矩谁都不为换行重写文件。」
锚点：resume.py:33 / ask.py:80。

本件钉死三件事：
① LF / CRLF / 混合 / 孤 \\r 在两个锚点上结果一致（同一归一口径）；
② 读不改盘（读完字节原样）；
③ 两锚点同口径（源码守卫，防以后只改一处）。
"""
from __future__ import annotations

import inspect

from loom.resume import sig_v2
from loom.study.ask import _split_sections

_VARIANTS = {
    "lf":   "# 甲\n正文一\n正文二\n",
    "crlf": "# 甲\r\n正文一\r\n正文二\r\n",
    "mix":  "# 甲\r\n正文一\n正文二\r\n",
    "cr":   "# 甲\r正文一\r正文二\r",
}


def test_sig_v2_换行不敏感():
    base = None
    for key, text in _VARIANTS.items():
        s = sig_v2("sys", [("a.md", text)], [], "prev", {})
        if base is None:
            base = s
        assert s == base, f"{key} 与 lf 的签名不一致"


def test_split_sections_换行不敏感():
    base = None
    for key, text in _VARIANTS.items():
        secs = _split_sections(text)
        if base is None:
            base = secs
        assert secs == base, f"{key} 与 lf 的切段不一致"


def test_读不改盘(tmp_path):
    p = tmp_path / "book.md"
    p.write_bytes(_VARIANTS["crlf"].encode("utf-8"))
    before = p.read_bytes()
    text = p.read_text(encoding="utf-8")
    sig_v2("sys", [("book.md", text)], [], "prev", {})
    _split_sections(text)
    assert p.read_bytes() == before


def test_两锚点同口径():
    src_r = inspect.getsource(sig_v2)
    src_a = inspect.getsource(_split_sections)
    for src in (src_r, src_a):
        assert '.replace("\\r\\n", "\\n")' in src
        assert '.replace("\\r", "\\n")' in src
