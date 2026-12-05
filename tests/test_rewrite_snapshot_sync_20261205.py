# -*- coding: utf-8 -*-
"""回归：rewrite.apply_rewrites 的快照同步口径（2026-12-05 修 P1 后）。

核心断言：**正文里没替换成功的 pair，绝不许动快照。**

为什么这条重要（实测复现的旧缺陷，`loom/rewrite.py:87` 旧条件）：
旧条件写的是 `all(old in s for old, _ in todo)` —— 只看「快照里有没有」，
**没看「正文里改成功没有」**。于是「AI 想改第 N 句、而作者已手改第 N 句」时：
- 正文里 `old` 找不到 ⇒ `applied=0`、`missed` 有值（正文一个字没动）；
- 但快照里 `old` 还在 ⇒ 走 surgical，把快照那句换成 AI 新句。

结果两边脱节：作者的「我手改的」从快照消失，下次 `learn()` 会把它当 AI 原文
⇒ 直接动摇硬约束「指纹只学作者改动」的可验证性。
（`missed` 只是把「这条没落地」报给作者，数据其实已经改坏了。）
"""
from __future__ import annotations

import pytest

from loom import paths, rewrite

AI = "第一句AI写的。第二句AI写的。第三句AI写的。"
AUTHORED = "第一句AI写的。第二句我手改的。第三句AI写的。"


def _mk(tmp_path, body: str, snap: str):
    (tmp_path / "loom.toml").write_text('[novel]\ntitle = "T"\n', encoding="utf-8")
    (tmp_path / "正文").mkdir(exist_ok=True)
    (tmp_path / "正文" / ".原稿").mkdir(exist_ok=True)
    (tmp_path / paths.chapter_rel(1)).write_text("# 第1章\n" + body + "\n", encoding="utf-8")
    (tmp_path / paths.snapshot_path(tmp_path, 1).relative_to(tmp_path)).write_text(
        "# 第1章\n" + snap + "\n", encoding="utf-8")
    return tmp_path


def _read(p) -> str:
    return p.read_text(encoding="utf-8").strip().replace("# 第1章\n", "")


def _snap(root) -> str:
    return _read(root / paths.snapshot_path(root, 1).relative_to(root))


def _body(root) -> str:
    return _read(root / paths.chapter_rel(1))


def test_正常路径_只同步落地的那条_作者手改仍是learn信号(tmp_path):
    """AI 改第3句、作者手改第2句 → 快照第3句跟着改，第2句保持 AI 原文。"""
    root = _mk(tmp_path, AUTHORED, AI)
    res = rewrite.apply_rewrites(root, 1, AUTHORED, [("第三句AI写的", "第三句AI改过的")])

    snap = _snap(root)
    assert res["applied"] == 1
    assert res["missed"] == []
    assert res["snapshot"] == "surgical"
    assert "第三句AI改过的" in snap          # 落地的那条已同步
    assert "第二句AI写的" in snap            # ← 关键：作者手改那句仍是 AI 原文
    assert "第二句我手改的" not in snap      # 作者手改没有被写进快照


def test_AI想改的句子作者已手改_快照绝不许混入AI新句(tmp_path):
    """P1 回归：applied=0 时，快照一个字都不许动成 AI 新句。

    修前：快照会变成「第二句AI又改的」→ 作者手改从快照消失 → 污染 learn。
    """
    root = _mk(tmp_path, AUTHORED, AI)
    res = rewrite.apply_rewrites(root, 1, AUTHORED, [("第二句AI写的", "第二句AI又改的")])

    snap = _snap(root)
    body = _body(root)
    assert res["applied"] == 0
    assert res["missed"] == ["第二句AI写的"]   # 要如实报给作者
    assert "第二句我手改的" in body            # 正文原样（作者手改在）
    assert "第二句AI又改的" not in snap        # ← 核心断言：AI 未落地的改动不许进快照


def test_落地的那条不在快照里_退化为整章基线(tmp_path):
    """作者手改过 AI 想改的那段 → rebased：快照整章退化为正文（只丢信号，不污染）。"""
    # 正文作者手改第2句，快照里第3句也被作者改过（模拟作者改了两处）
    root = _mk(tmp_path, AUTHORED, "第一句AI写的。第二句AI写的。第三句我手改的。")
    res = rewrite.apply_rewrites(root, 1, AUTHORED, [("第三句AI写的", "第三句AI改过的")])

    assert res["snapshot"] == "rebased"
    assert _snap(root) == _body(root)   # 整章基线一致；不残留任何 AI 未落地改动


def test_作者一个字没改时_AI改动不产生learn信号(tmp_path):
    """对照：正文==快照（作者没改），AI 改一句 → 两边同时改，diff 为空。"""
    root = _mk(tmp_path, AI, AI)
    res = rewrite.apply_rewrites(root, 1, AI, [("第三句AI写的", "第三句AI改过的")])

    assert res["applied"] == 1
    assert res["snapshot"] == "surgical"
    assert _body(root) == _snap(root)   # learn 看不到任何 diff → 零信号


def test_多条里部分落地_只同步落地那几条(tmp_path):
    """一批 3 条，只有 2 条在正文里找得到 → 快照只同步这 2 条。"""
    body = "第一句AI写的。第二句AI写的。第三句AI写的。"
    snap = "第一句AI写的。第二句AI写的。第三句AI写的。"
    root = _mk(tmp_path, body, snap)
    res = rewrite.apply_rewrites(root, 1, body, [
        ("第一句AI写的", "第一句AI改过的"),
        ("第二句AI写的", "第二句AI改过的"),
        ("不存在的句子", "不该落地"),
    ])

    snap_after = _snap(root)
    assert res["applied"] == 2
    assert res["missed"] == ["不存在的句子"]
    assert "第一句AI改过的" in snap_after
    assert "第二句AI改过的" in snap_after
    assert "不该落地" not in snap_after
