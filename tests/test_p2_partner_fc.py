# -*- coding: utf-8 -*-
"""P2 验收：领航员走原生函数调用（FC）时不丢既有铁律。

只用 `_fc_backend` 夹具（内存里、不联网、不触真实后端），覆盖三条最容易做错的：
1. **FC 下不拼文本契约、改拼覆盖段**（否则模型会照旧写「用:」块，写了也不执行）；
2. **提了候选卡立刻终结**（真机事故：继续 complete 会重提同样的卡，3→6 张）；
3. **首调失败回落文本协议**，且**不重复落 user**（回落不能出现两条 user 事件）。
"""
from __future__ import annotations

import json

from _fc_backend import FCStreamBackend

from loom import partner, partner_context, partner_store


def _proposal_call(cid="call_p"):
    return {"index": 0, "id": cid, "name": "propose_setting",
            "arguments": json.dumps({"落点": "外置大脑/设定集/50-自定义/测试-新项.md",
                                     "内容": "这是一个测试条目"}, ensure_ascii=False)}


def _turn(*deltas, finish="tool_calls"):
    return {"deltas": list(deltas), "finish_reason": finish,
            "usage": {"prompt_tokens": 5, "completion_tokens": 6, "total_tokens": 11}}


def test_fc_系统提示用覆盖段而不是文本契约(project):
    s_fc, _u = partner_context.assemble(project, [], fc=True)
    s_txt, _u2 = partner_context.assemble(project, [], fc=False)
    assert partner_context.FC_CONTRACT_OVERRIDE in s_fc
    assert "函数调用" in s_fc
    # 文本协议的工具契约段（## Tools…TOOL:）不该出现在 FC 的 system 里
    assert "TOOL: 提设定" not in s_fc
    assert "TOOL: 提设定" in s_txt, "文本路径的契约段不该被改动"
    assert partner_context.FC_CONTRACT_OVERRIDE not in s_txt


def test_fc_提了卡立刻终结且不再re_complete(project, quiet_mode):
    backend = FCStreamBackend([
        # 第 1 轮：读类工具（实测模型就是这么起手的）
        _turn({"tool_calls": [{"index": 0, "id": "call_r", "name": "read_file",
                               "arguments": json.dumps({"路径": "外置大脑/设定集/00-立项.md"},
                                                       ensure_ascii=False)}]}),
        # 第 2 轮：提候选卡
        _turn({"tool_calls": [_proposal_call()]}),
    ])
    events: list = []
    partner.run_turn(project, "把「代价」记一条", backend, emit=events.append, ts="t-fc-1")

    kinds = [e.get("t") for e in events]
    assert kinds.count("proposal") == 1, kinds
    # tool 事件排在 proposal 之前（先落工具、再落卡）
    first_tool = kinds.index("tool")
    assert first_tool < kinds.index("proposal"), kinds
    # **核心命题**：提了卡之后不再 re-complete（否则会重提）
    assert backend.fc_call_count == 2, f"提卡后又调了一次模型: {backend.fc_call_count}"
    # 一张卡，且带服务端绑定字段
    prop = next(e for e in events if e.get("t") == "proposal")
    assert prop.get("slot") and prop.get("content")
    # 没有走文本路径的轮次。注意 `text_call_count` 可能为 1：那是 `run_tool` 出卡前的
    # `_agent_review`（杂话自检）走 `complete()` 的旁路调用，**不是**文本协议轮次，别混。
    assert backend.text_call_count <= 1


class _BoomOnFirstFC(FCStreamBackend):
    """首调就抛（模拟端点不认 tools），但文本方法正常。"""

    def complete_with_tools(self, *a, **kw):
        raise RuntimeError("endpoint rejects tools")


def test_fc_首调失败回落文本且只落一条user(project):
    backend = _BoomOnFirstFC(text_replies=["我按文本协议答一句"])
    events: list = []
    partner.run_turn(project, "帮我看看地基", backend, emit=events.append, ts="t-fc-2")

    kinds = [e.get("t") for e in events]
    assert kinds.count("user") == 1, kinds            # 回落不重复落 user
    assert backend.text_call_count >= 1, "没回落到文本协议"
    assert any(e.get("t") == "status" and "文本协议" in str(e.get("text")) for e in events), kinds
    assert any(e.get("t") == "assistant" for e in events), kinds
    # 回落不该产出候选卡
    assert not any(e.get("t") == "proposal" for e in events), kinds


def test_文本后端行为不变(project):
    """没有 complete_with_tools 的后端仍然走原文本路径（既有测试的兼容性，这里只做最小确认）。"""
    class _TextOnly:
        def __init__(self):
            self.calls = 0

        def complete(self, system, user, **kw):
            self.calls += 1
            return "我只说话，不动手。"

    b = _TextOnly()
    events: list = []
    partner.run_turn(project, "随便聊聊", b, emit=events.append, ts="t-txt-1")
    assert b.calls == 1
    assert any(e.get("t") == "assistant" for e in events)
    assert not any(e.get("t") == "proposal" for e in events)
    assert len(partner_store.read_events(project)) >= 2   # user + assistant
