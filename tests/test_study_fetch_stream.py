# -*- coding: utf-8 -*-
"""T20 测试：独立页取稿端点 `POST /api/study/video/fetch` 必须把五段进度也转发出来。

背景（需求方实测）：这条端点原来**没挂 sink**，只发一条「正在取稿…」⇒ 走这个入口
跑一次 → `status 事件数 = 1`、**出现过的阶段 = 无**。而书房对话那条（`ask.py`
的 `_tool_with_progress`）是有的。作者 2026-11-23 选"接上"。

三条断言：
1. NDJSON 流里除了那条初始 status 之外，**至少还有一条带 `stage` 的 status**；
2. `stage` 只在 `stage_of` 认得出时才放（认不出就不放这个键）；
3. sink 在 `finally` **被复原**（跑完 `_v._progress_sink` 回到旧值 / None）。
"""
from __future__ import annotations

import json

import pytest

from loom.study import video as V


def _events(stream_text: str) -> list[dict]:
    out = []
    for line in (stream_text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if isinstance(ev, dict):
            out.append(ev)
    return out


@pytest.fixture
def fake_fetch(monkeypatch):
    """把 `fetch_text` 换成一个"边跑边吐两行 bv 日志"的假实现。

    真跑会外发 B 站，这里只模拟它调用 `_forward_line` 的那一刻——这正是端点
    挂 sink 之后应该被接到的东西。
    """
    def _fake(target, *, start=None, end=None, ocr=True, timeout=1800, runner=None):
        V._forward_line("本地转写中…(第 1/190 分钟)")     # 认得：转写字幕
        V._forward_line("随便一句认不出的旁白")            # 认不出：不该带 stage
        V._forward_line("抽帧 第 1 帧")                    # 认得：抽帧与OCR
        return {"ok": True, "证据": {"text": "转写正文", "images": []}, "原文": "{}"}

    monkeypatch.setattr(V, "fetch_text", _fake)
    return _fake


async def _drain(it) -> list[str]:
    """把 body_iterator 收干：Starlette 会包成 async generator，也兼容同步生成器。"""
    chunks: list[str] = []
    if hasattr(it, "__aiter__"):
        async for c in it:
            chunks.append(c.decode("utf-8") if isinstance(c, bytes) else str(c))
        return chunks
    for c in it:
        chunks.append(c.decode("utf-8") if isinstance(c, bytes) else str(c))
    return chunks


def _run_endpoint() -> list[dict]:
    """直接调端点函数，把 StreamingResponse 的 body 读成事件列表。"""
    import asyncio

    from loom.study import VideoFetchBody
    import loom.study as study

    resp = study.video_fetch(VideoFetchBody(target="BV1xx", ocr=False))
    it = getattr(resp, "body_iterator", None)
    assert it is not None, "端点没返回 StreamingResponse"
    chunks = asyncio.run(_drain(it))
    return _events("".join(chunks))


def test_独立页取稿要转发带stage的进度(fake_fetch):
    """**核心断言**：除了那条初始 status，至少还有一条带 `stage` 的 status。

    改前（端点没挂 sink）这条会红 —— 那时整个流里只有 1 条 status、且没有 `stage`。
    """
    evs = _run_endpoint()
    statuses = [e for e in evs if e.get("t") == "status"]
    assert len(statuses) >= 3, f"status 事件太少（{len(statuses)} 条），取稿进度没转发：{evs}"
    staged = [e for e in statuses if e.get("stage")]
    assert staged, f"一条带 stage 的 status 都没有：{evs}"
    # 认出的那两行分别落在「转写字幕」「抽帧与OCR」
    stages = {e["stage"] for e in staged}
    assert V.STAGE_TRANS in stages and V.STAGE_FRAMES in stages, stages
    # 认不出的那行**不许**带 stage（让前端保持上一段）
    for e in statuses:
        if "旁白" in str(e.get("text") or ""):
            assert "stage" not in e, e
    # done 事件照旧
    assert any(e.get("t") == "done" for e in evs), evs


def test_取稿跑完要把sink复原(fake_fetch, monkeypatch):
    """`finally` 那条：端点跑完不许把 sink 留成全局（否则下一步别的活会接到它的行）。"""
    old = V.set_progress_sink(None)      # 先摘掉，确保起点干净
    try:
        _run_endpoint()
        assert V._progress_sink is None, f"跑完 sink 没复原：{V._progress_sink}"
    finally:
        V.set_progress_sink(old)


def test_取稿失败时也要复原sink(monkeypatch):
    """异常路径同样要复原（`finally` 而不是 `except` 里）。"""
    def _boom(*a, **kw):
        raise RuntimeError("取稿炸了（测试注入）")

    monkeypatch.setattr(V, "fetch_text", _boom)
    old = V.set_progress_sink(None)
    try:
        evs = _run_endpoint()
        assert any(e.get("t") == "error" for e in evs), evs
        assert V._progress_sink is None, f"异常路径没复原 sink：{V._progress_sink}"
    finally:
        V.set_progress_sink(old)
