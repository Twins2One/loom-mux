# -*- coding: utf-8 -*-
"""P7 后端半批验收（G-3a / 3a-2 / 3a-3 / 3b / 3d）：书房出卡这条链的**后端**。

这批的病灶写在设计 §4.7：
- 书房与书**根不同**（书房=知识库，书=项目根），所以「提设定」在书房出的卡没人能确认；
- `agent-<角色>.jsonl` 是书房与智库**共用一份**，靠 `via` 才分得清这一轮谁发起的；
- 书房工具面走 `_ROLE_TOOLS` 白名单，`ToolSpec.roles` 在那条路上**不参与**——不登记就根本看不见；
- `_RoleToolset.run` 原来把一切压成 `{ok,text}`，proposal 和 `_side` 被吃掉 = 卡永远上不了屏。

前端（G-3e）与端点（G-3c）另有人负责；这里钉的是"卡能被造出来、能落进 jsonl 被找到"。
"""
from __future__ import annotations

import asyncio
import json

import pytest

from conftest import FakeBackend

from loom import action_gate, collab, partner_store, partner_tools


# ── G-3a：工具本身 ─────────────────────────────────────────────────────────
def test_提教材只在知识顾问的工具面里():
    spec = partner_tools.REGISTRY["提教材"]
    assert spec.roles == ("知识顾问",), "书内知识顾问不该看见它（反向守卫在 run_tool 里）"
    assert spec.mutates is True, "它出的是候选卡，不能直接写盘"
    assert "提教材" in partner_tools.visible_tools("知识顾问")
    assert "提教材" not in partner_tools.visible_tools("领航员")


def test_提教材落点归一(tmp_path):
    h = partner_tools._handle_ti_jiaocai
    assert h(tmp_path, 落点="心理学/认知偏差", 内容="正文") == {
        "slot": "教材/心理学/认知偏差.md", "content": "正文"}
    assert h(tmp_path, 落点="素材/心理学/锚定.md", 内容="x")["slot"] == "素材/心理学/锚定.md"
    for bad in ({"落点": "", "内容": "c"}, {"落点": "教材/../x", "内容": "c"},
                {"落点": "C:/x/y.md", "内容": "c"}, {"落点": "教材/只有一级", "内容": "c"},
                {"落点": "教材/心理/册", "内容": ""}):
        with pytest.raises(ValueError):
            h(tmp_path, **bad)


def test_提教材在书房白名单里():
    """G-3a-3：`_RoleToolset` 走 `_ROLE_TOOLS`，`ToolSpec.roles` 在那条路上不参与。"""
    from loom.study import ask as study_ask
    assert "提教材" in study_ask._ROLE_TOOLS["知识顾问"]
    schema = study_ask._toolset_for("知识顾问").schema()
    names = {s["function"]["name"] for s in schema}
    from loom.agent_chat import _TOOL_ASCII
    assert _TOOL_ASCII["提教材"] in names


# ── G-3a-2：两条通道守卫（缺一个就漏）────────────────────────────────────────
def _ctx(role="知识顾问", via="书房"):
    action_gate.begin_turn(role=role, via=via, mode="安静", author_text="把这期视频提成教材")


def test_书房里用提设定被拒(tmp_path):
    _ctx()
    ev = partner_tools.run_tool(tmp_path, "提设定",
                                {"落点": "知识库/教材/心理/册.md#节", "内容": "x"}, ts="t1")
    assert ev["t"] == "result" and "提教材" in ev["text"]
    assert "proposal" not in ev.get("t", "")


def test_书里用提教材被拒(tmp_path):
    # 先过 `roles` 门（asker=知识顾问），再让**通道守卫**拦住它——
    # 这正是 G-3a-2 ② 存在的理由：`roles` 是全局的，书内知识顾问也会看见它。
    _ctx(role="知识顾问", via="")
    ev = partner_tools.run_tool(tmp_path, "提教材",
                                {"落点": "教材/心理/册", "内容": "x"}, ts="t1")
    assert ev["t"] == "result" and "书房" in ev["text"]


def test_没有轮上下文时通道守卫不拦(tmp_path):
    """CLI/脚本/夹具直接调工具没有 via 可言（门槛同理），不该被通道守卫挡死。

    `roles` 那道越权门是既有纪律、与本批无关：所以这里先把本轮询问人摆成知识顾问。
    """
    action_gate.reset()
    collab.begin_turn("知识顾问")
    try:
        ev = partner_tools.run_tool(tmp_path, "提教材", {"落点": "教材/心理/册", "内容": "x"},
                                    ts="t1")
        assert ev["t"] == "proposal", ev
    finally:
        collab.begin_turn("")


# ① 书房白名单：`_RoleToolset` 走 _ROLE_TOOLS 白名单，schema 里要真出现
def test_书房白名单里的名字_ASCII映射齐全():
    from loom.agent_chat import _ASCII_TO_TOOL, _TOOL_ASCII
    assert "提教材" in _TOOL_ASCII
    assert _ASCII_TO_TOOL[_TOOL_ASCII["提教材"]] == "提教材"


# ── G-3b：`_RoleToolset.run` 透传 proposal 与 `_side` ───────────────────────
def test_RoleToolset_透传候选卡():
    from loom.study import ask as study_ask
    _ctx()
    ts = study_ask._toolset_for("知识顾问")
    got = ts.run("提教材", {"落点": "教材/心理/认知偏差", "内容": "概要"})
    assert got["ok"] is True
    card = got["proposal"]
    assert card["t"] == "proposal" and card["slot"] == "教材/心理/认知偏差.md"
    assert card["review_pending"] is True
    assert "_side" not in card, "`_side` 必须摘到 side 字段里，不许留在卡上"


def test_card_from_把卡和副作用一起上屏():
    from loom.study.ask import _card_from
    evs: list = []
    got = {"ok": True, "text": "", "proposal": {"t": "proposal", "id": "p-1"},
           "side": [{"t": "gate", "kind": "skipped"}]}
    assert _card_from(got, evs.append) is True
    assert [e["t"] for e in evs] == ["proposal", "gate"]
    assert _card_from({"ok": True, "text": "x"}, evs.append) is False
    assert [e["t"] for e in evs] == ["proposal", "gate"], "没卡就不许动事件流"


# ── G-3d：书房事件真的落进 agent-<角色>.jsonl（带 via / conversation_id）────
def _consume(response):
    async def run():
        return [part async for part in response.body_iterator]
    return asyncio.run(run())


def _fake_ask(events):
    def ask(question, emit, **kw):
        for ev in events:
            emit(ev)
        return ""
    return ask


def test_书房事件落盘带via与卡片(monkeypatch):
    from loom.study import ask as ask_module
    import loom.study as study
    from loom.study.library import library_root

    monkeypatch.setattr(ask_module, "ask", _fake_ask([
        {"t": "delta", "text": "我整理成一张卡。"},
        {"t": "status", "text": "正在整理"},
        {"t": "proposal", "id": "p-书房-1", "slot": "教材/心理/认知偏差.md",
         "content": "概要", "review_pending": True},
    ]))
    action_gate.reset()
    resp = study.ask_route(study.AskBody(question="把这期视频提成教材", role="知识顾问"))
    _consume(resp)

    from loom import agent_chat
    evs = agent_chat.history(library_root(), "知识顾问")
    kinds = [e.get("t") for e in evs]
    assert "user" in kinds and "assistant" in kinds and "proposal" in kinds, kinds
    assert "delta" not in kinds, "流式协议不该进历史"
    assert all(e.get("via") == "书房" for e in evs), [e.get("via") for e in evs]
    assert all(e.get("conversation_id") for e in evs)

    # 最重要的那条：书房的卡能被**知识库根**找到（书根那条确认链看不到它）
    found = partner_store.find_proposal(library_root(), "p-书房-1")
    assert found is not None and found.get("slot") == "教材/心理/认知偏差.md"


def test_书房伙伴不写历史和角色表外的名字(monkeypatch):
    """`_chat_rel` 只认 `_ALL_ROLES`；「书房伙伴」不在表里 ⇒ 宁可不落，也不许写坏路径。"""
    from loom.study import ask as ask_module
    import loom.study as study
    from loom.study.library import library_root

    monkeypatch.setattr(ask_module, "ask", _fake_ask([{"t": "delta", "text": "答"}]))
    _consume(study.ask_route(study.AskBody(question="随口问一句", role="")))
    p = library_root() / ".伙伴对话"
    assert not p.exists() or not list(p.glob("agent-书房伙伴.jsonl"))


# ── G-4：落笔记改卡（提案时只"理解"、确认时才写盘）────────────────────────────
class _NoteBackend:
    """material.organize 的假模型：吐一份标准笔记。"""

    def __init__(self):
        self.calls = 0

    def complete(self, system, user, on_chunk=None, **kw):
        self.calls += 1
        return "# 锚定效应\n\n## 一句话\n先入为主\n\n## 要点\n- 甲"


def test_落笔记出卡且提案阶段不写盘(monkeypatch):
    from loom import partner_tools as pt
    from loom.study import library_root
    be = _NoteBackend()
    _ctx()
    out = pt.run_tool(library_root(), "落笔记", {"标题": "锚定笔记", "稿子": "原稿正文"},
                      ts="t-nb", backend=be)
    assert out["t"] == "proposal", out
    assert out["slot"].startswith("素材/") and out["slot"].endswith("锚定笔记.md")
    assert "先入为主" in out["content"]
    assert be.calls >= 1
    # 提案阶段**不写盘**
    assert not list(library_root().rglob("*锚定笔记*"))


def test_落笔记的卡能被书房端点确认落盘(monkeypatch):
    """端到端：落笔记 → 卡在 jsonl 里（这里手工落一条等价事件）→ 端点写进 素材/。"""
    import loom.study as study
    from loom.study import library_root
    from loom import agent_chat

    card = {"t": "proposal", "id": "p-note-1", "slot": "素材/取稿笔记/锚定笔记.md",
            "content": "# 锚定效应\n\n先入为主", "角色": "知识顾问",
            "via": "书房", "conversation_id": "默认", "review_pending": True}
    agent_chat._append_event(library_root(), "知识顾问", card)
    resp = study.proposal_confirm_ep(study.ProposalConfirmBody(proposal_id="p-note-1"))
    out = resp if isinstance(resp, dict) else None
    assert out and out.get("ok") is True, out
    assert out["kind"] == "素材"
    saved = list((library_root() / "素材").rglob("锚定笔记*.md"))
    assert saved and "先入为主" in saved[0].read_text(encoding="utf-8")


def test_落笔记在书里被拒(monkeypatch):
    from loom import partner_tools as pt
    from loom.study import library_root
    _ctx(role="知识顾问", via="")
    out = pt.run_tool(library_root(), "落笔记", {"标题": "x", "稿子": "y"}, ts="t",
                      backend=_NoteBackend())
    assert out["t"] == "result" and "书房" in out["text"]


def test_organize_只理解不写盘_ingest_行为不变(monkeypatch):
    """G-4 的拆分要求：`organize` 不写盘；`ingest` 仍是"理解+写盘"一次做完（对外逐字不变）。"""
    from loom.study import material
    from loom.study import library_root

    evs: list = []
    note = material.organize(" organização 测试稿", "原稿", evs.append, backend=_NoteBackend())
    assert note.startswith("# 锚定效应")
    assert not list(library_root().rglob("*organização*")), "organize 不该写盘"

    evs2: list = []
    material.ingest("ingest 测试稿", "原稿", evs2.append, backend=_NoteBackend())
    kinds = [e.get("t") for e in evs2]
    assert "done" in kinds, kinds
    done = next(e for e in evs2 if e["t"] == "done")
    assert done.get("路径") and (library_root() / "素材").exists()


# ── 书房出卡后的异步自检（裁定 ③ / ⑤）────────────────────────────────────────
def test_书房出卡触发自检且只比正文(monkeypatch):
    from loom import proposal_review
    from loom.study import ask as study_ask

    seen: dict = {}

    def _fake_spawn(cards, **kw):
        seen["cards"] = cards
        seen.update(kw)
        return None

    monkeypatch.setattr(proposal_review, "spawn", _fake_spawn)
    card = {"t": "proposal", "id": "p-书房-rv", "slot": "教材/心理/册.md",
            "content": "概要", "ts": "t-rv"}
    evs: list = []
    study_ask._review_card(card, evs.append, said="模型这一轮的正文", author_text="提成教材")
    assert seen["cards"] == [card]
    # 书房没有思维链 ⇒ 不传 reasoning（走裁定 ⑤ 的"只比正文"那条路）
    assert not seen.get("reasoning")
    assert seen.get("said") and seen.get("author_text")
    assert seen.get("mode") == "书房"
    assert seen.get("emit") == evs.append      # 绑定方法用值比；is 永远不等


def test_自检失败不许把书房问答搞崩(monkeypatch):
    from loom import proposal_review
    from loom.study import ask as study_ask

    def _boom(*a, **k):
        raise RuntimeError("自检崩了")

    monkeypatch.setattr(proposal_review, "spawn", _boom)
    study_ask._review_card({"t": "proposal", "id": "x"}, lambda e: None, said="s")
    # 不抛 == 通过（自检是旁路）


# ── 书房对话回读（刷新后还能看到卡与 review）──────────────────────────────────
def test_回读只给本通道且按会话过滤(monkeypatch):
    """同一份 `agent-知识顾问.jsonl` 里混着智库问答，回读必须按 `via=="书房"` 过滤。"""
    import loom.study as study
    from loom import agent_chat
    from loom.study import library_root

    lib = library_root()
    agent_chat._append_event(lib, "知识顾问", {
        "t": "user", "text": "智库问的", "via": "", "conversation_id": "默认"})
    agent_chat._append_event(lib, "知识顾问", {
        "t": "user", "text": "书房问的", "via": "书房", "conversation_id": "默认"})
    agent_chat._append_event(lib, "知识顾问", {
        "t": "proposal", "id": "p-h1", "slot": "教材/心理/册.md", "content": "概要",
        "via": "书房", "conversation_id": "默认", "review_pending": True})
    agent_chat._append_event(lib, "知识顾问", {
        "t": "review", "id": "p-h1", "verdict": "clean", "why": "",
        "via": "书房", "conversation_id": "默认"})
    agent_chat._append_event(lib, "知识顾问", {
        "t": "user", "text": "另一个会话", "via": "书房", "conversation_id": "第二"})
    agent_chat._append_event(lib, "知识顾问", {
        "t": "delta", "text": "流式协议不进历史", "via": "书房", "conversation_id": "默认"})

    # 直接调端点函数时要给全默认值（`Query(...)` 的默认值是对象，不是字符串）
    out = study.agent_history_ep(role="知识顾问", conversation_id="默认", limit=80)
    texts = [e.get("text") for e in out["事件"]]
    assert "智库问的" not in texts, "智库问答漏进书房回读了"
    assert "书房问的" in texts
    assert "另一个会话" not in texts, "没按 conversation_id 过滤"
    kinds = [e["t"] for e in out["事件"]]
    assert "proposal" in kinds and "review" in kinds
    assert "delta" not in kinds, "流式协议不该进历史"


def test_回读给错角色名说清楚():
    import loom.study as study
    out = study.agent_history_ep(role="不存在的人", conversation_id="默认", limit=80)
    assert out["ok"] is False and out["code"] == "bad_role"

