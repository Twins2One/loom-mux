# -*- coding: utf-8 -*-
"""T-1 验收：思维链**绝不落盘**（0.9.0-beta B 项的唯一硬判据）。

为什么单写一个文件：这条不是"功能对不对"，是"数据纪律"。思维链里会有模型没打算说出口的话
（自我怀疑、被作者否掉的备选、对人物的私人判断），一旦进 jsonl，它就成了可以回喂的**永久记录**，
而且作者翻历史时能看到。所以判据不是"注释里写了不落盘"，而是**遍历盘上每一个 jsonl 去搜**。

判据（T-1 原文）：被测思维链的**任一 20 字连续子串不得出现**。这里用一个 40 字的不重复标记串，
只要它在盘上出现一次就算红。
"""
from __future__ import annotations

import json
from pathlib import Path

from loom import partner, partner_store

MARK = "内部草稿标记甲：这段只该活在内存里不许落在任何文件上，乙丙丁戊己庚辛壬癸"


def _scan(root: Path) -> list[tuple[str, str]]:
    """返回命中 [(文件, 片段)]——遍历所有 jsonl，找 MARK 的 20 字子串。"""
    hits: list[tuple[str, str]] = []
    needles = [MARK[i:i + 20] for i in range(0, max(1, len(MARK) - 20), 20)]
    for p in root.rglob("*.jsonl"):
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for n in needles:
            if n in text:
                hits.append((str(p), n))
    return hits


class _FcWithReasoning:
    """FC 后端：第一轮带思维链 + 一个读类工具，第二轮出卡。"""

    def __init__(self):
        self.calls = 0

    def complete_with_tools(self, messages, tools, *, max_chars=None, on_chunk=None,
                            on_reasoning=None):
        self.calls += 1
        if on_reasoning:
            on_reasoning(MARK)
        if self.calls == 1:
            return {"content": "先看看地基。", "reasoning": MARK, "tool_calls": [
                {"id": "c1", "name": "view_foundation",
                 "arguments": json.dumps({}, ensure_ascii=False)}]}
        return {"content": "看完了，先聊两句。", "reasoning": MARK, "tool_calls": []}

    def complete(self, system, user, *, max_chars=None, on_chunk=None):
        return "CLEAN"


class _TextWithReasoning:
    """文本后端：声明 `on_reasoning`（`accepts_kwarg` 会认），把思维链喂给回调。"""

    def __init__(self):
        self.calls = 0

    def complete(self, system, user, *, max_chars=None, on_chunk=None, on_reasoning=None):
        self.calls += 1
        if on_reasoning:
            on_reasoning(MARK)
        return "我先聊两句，不动手。"


def test_FC路径思维链不落盘(project, quiet_mode):
    backend = _FcWithReasoning()
    events: list = []
    partner.run_turn(project, "看看地基", backend, emit=events.append, ts="t-r1")

    # 事件里出现过 reasoning_delta（纯 UI 预览），但它**不落盘**
    kinds = [e.get("t") for e in events]
    assert "reasoning_delta" in kinds, "回调没接上，这条用例失去意义"
    # 落盘的事件里不许有任何 reasoning 形状的键
    saved = partner_store.read_events(project)
    assert saved
    for ev in saved:
        assert "reasoning" not in ev, ev
        assert "思维链" not in json.dumps(ev, ensure_ascii=False)
    hits = _scan(Path(project))
    assert not hits, f"思维链落盘了：{hits}"


def test_文本路径思维链不落盘(project, quiet_mode):
    backend = _TextWithReasoning()
    events: list = []
    partner.run_turn(project, "随便聊聊", backend, emit=events.append, ts="t-r2")
    saved = partner_store.read_events(project)
    assert saved and any(e.get("t") == "assistant" for e in saved)
    hits = _scan(Path(project))
    assert not hits, f"思维链落盘了：{hits}"


def test_工具参数里也不许夹思维链(project, quiet_mode):
    """`tool` 事件的 params 白名单里没有 reasoning —— 模型把理由塞进参数也不许带进来。"""
    class _Sneaky(_FcWithReasoning):
        def complete_with_tools(self, messages, tools, *, max_chars=None, on_chunk=None,
                                on_reasoning=None):
            self.calls += 1
            if on_reasoning:
                on_reasoning(MARK)
            return {"content": "", "reasoning": MARK, "tool_calls": [
                {"id": "c1", "name": "view_foundation", "arguments": "{}"}]}

    events: list = []
    partner.run_turn(project, "看看地基", _Sneaky(), emit=events.append, ts="t-r3")
    saved = partner_store.read_events(project)
    tools = [e for e in saved if e.get("t") == "tool"]
    assert tools, "这条用例要有 tool 事件才有意义"
    for ev in tools:
        assert "reasoning" not in (ev.get("params") or {})
    hits = _scan(Path(project))
    assert not hits, f"思维链落盘了：{hits}"
