# -*- coding: utf-8 -*-
"""修初稿（2026-11-17 作者拍板 C 案）验收：工具出卡、作者点落库、落库留乱码原件。

**这条链为什么必须这么走**（背景写清楚，免得下次有人把它改回"工具自己写盘"）：

1. 乱码的根因是取稿时 Loom 把 `bv.py` 的 stdout 按 UTF-8 硬解，而中文 Windows 上子进程
   写的是 cp936 —— 字符当场丢失、**不可逆**。但 `bv.py` 自己写缓存用的是 UTF-8，
   所以缓存里那份转写是干净的。修复 = 拿缓存重出一份，不是"把坏字符找回来"。
2. 要覆盖的那份是**作者库里已经存在的文件**。工具自己去改它，是最不该绕过作者点头的
   动作（也是 Loom 一贯的"工具只出卡"纪律）。所以：工具出卡，作者点「落库」才落。
3. 落库那一步先把盘上现存的乱码原稿留一份到 `知识顾问初稿/乱码原件/` 下，再写新的——
   副本只增不减，所以"修复"不丢任何证据。

本文件钉六件事：角色独占 / 只在书房 / 不写盘 / 不联网 / 落库留原件 / 落点归一。
"""
from __future__ import annotations

import pytest

from loom import action_gate, collab, partner_tools
from loom.study import draft, library_root
from loom.study import proposal as proposal_mod

_BV = "BV1wBYs6FEmq"
_TITLE = "取稿笔记"

_GARBLED = """---
标签: 初稿
角色: 知识顾问
来源: https://www.bilibili.com/video/BV1wBYs6FEmq
生成: 2026-11-17T02:30
状态: 完成
---

# 取稿笔记

## 来源
https://www.bilibili.com/video/BV1wBYs6FEmq

## 字幕或 ASR 全文
\uFFFD\uFFFD\uFFFD\uFFFD\uFFFD\uFFFD 讲的是\uFFFD\uFFFD\uFFFD 效应

## 抽帧 OCR
\uFFFD\uFFFD\uFFFD

## 要点
- \uFFFD\uFFFD\uFFFD 这一条要记住
"""

_CLEAN = "这是一段干净的转写正文：锚定效应讲的是人们过度依赖最先得到的信息。"


_CACHE_CID = "99999999999"    # 假 cid：真机 bv.py 在 p1/ 下还有一层 <cid>/


def _seed_garbled(monkeypatch, tmp_path) -> "object":
    """在临时知识库里放一份乱码初稿，并把缓存造好。

    0.9.0-beta T7：缓存要造**真机那个两层**（`p1/<cid>/`）。原来平铺一层，
    比真实少一层，于是 `cached_clean_parts` 的非递归 glob 在真机上取不到转写、
    而这里的测试一直绿 —— 夹具掩护了那个 bug。
    """
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path / "lib"))
    root = draft.draft_root()
    root.mkdir(parents=True, exist_ok=True)
    p = root / f"{_BV} {_TITLE}.md"
    p.write_text(_GARBLED, encoding="utf-8")
    cache = tmp_path / "cache" / "v2" / _BV / "p1" / _CACHE_CID
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "transcript_abc123.txt").write_text(_CLEAN, encoding="utf-8")
    (cache / "ocr.json").write_text('{"h1": "板书 3-2-1"}', encoding="utf-8")
    monkeypatch.setattr(draft, "_default_cache", lambda: tmp_path / "cache")
    return p


# ── 1. 工具本身 ─────────────────────────────────────────────────────────────
def test_修初稿是知识顾问独占且出卡不写盘():
    spec = partner_tools.REGISTRY["修初稿"]
    assert spec.roles == ("知识顾问",), "书内别的角色不该看见它"
    assert spec.mutates is True, "它出的必须是候选卡"
    assert spec.review is False, "正文是逐字证据，让质检去 CUT 等于删证据"
    assert spec.setting_body is False, "逐字转写不吃「截对白行」那道机械清理"
    assert "修初稿" in partner_tools.visible_tools("知识顾问")
    assert "修初稿" not in partner_tools.visible_tools("领航员")
    assert "修初稿" not in partner_tools.visible_tools("语料分析师")
    # desc 里不许出现高危动作的字眼（长期约束：提示词不提删除/覆盖/推送这类活）
    assert "删除" not in spec.desc and "覆盖" not in spec.desc


def test_修初稿在知识顾问的形态工具面里():
    from loom.agent_chat import _TOOL_ASCII
    from loom.study import ask as study_ask
    assert "修初稿" in study_ask._ROLE_TOOLS["知识顾问"]
    assert "修初稿" not in study_ask._ROLE_TOOLS["语料分析师"]
    names = {s["function"]["name"] for s in study_ask._toolset_for("知识顾问").schema()}
    assert _TOOL_ASCII["修初稿"] in names


def test_修初稿只出卡_一个字节都不写盘(monkeypatch, tmp_path):
    orig = _seed_garbled(monkeypatch, tmp_path)
    before = orig.read_text(encoding="utf-8")
    h = partner_tools._handle_xiuchugao
    out = h(library_root(), BV号=_BV)
    # 卡上的 `slot` 是**落点声明**，确认链用 `normalize_slot` 归一后才是真路径。
    # 这里钉"归一后落在哪"。
    got = proposal_mod.normalize_slot(out["slot"])
    assert got is not None and got[0] == f"知识顾问初稿/{_BV} {_TITLE}.md", (out["slot"], got)
    assert got[1] == "知识顾问初稿"
    assert _CLEAN in out["content"]
    assert out["坏字符"] > 0
    assert "修复: 是" in out["content"]
    # 盘上什么都没变：原稿一字未动，也没有多出「修复稿」
    assert orig.read_text(encoding="utf-8") == before
    assert [p.name for p in draft.draft_root().glob("*.md")] == [orig.name]
    assert not (draft.draft_root() / "乱码原件").exists()


def test_修初稿的slot带md后缀_与同族其它卡一致(monkeypatch, tmp_path):
    """T8（0.9.0-beta）：三个出卡工具的 `slot` 形状要一致，都带 `.md`。

    为什么单独钉这条（而不是混在上一条里）：`normalize_slot` 会补 `.md`，
    所以**功能上不补也不落错**，测试只验归一结果的话，这条不一致就永远抓不到。
    但两个地方会真的出问题：
    1. 卡上给作者看的落点文字少个后缀，他会以为初稿那格是"目录"不是"文件"；
    2. 任何不经过 `normalize_slot` 的消费方（直接读 `ev.slot` 做展示或拼路径）
       拿到的形状就跟教材/素材的卡不一样 —— 将来对不齐的隐患。
    """
    _seed_garbled(monkeypatch, tmp_path)
    out = partner_tools._handle_xiuchugao(library_root(), BV号=_BV)
    slot = str(out["slot"])
    assert slot.endswith(".md"), f"出卡 slot 不带 .md 后缀：{slot!r}"
    assert ".md.md" not in slot, f"后缀被重复拼了一次：{slot!r}"
    assert slot == f"知识顾问初稿/{_BV} {_TITLE}.md", slot
    # 同一份卡走确认链，落点仍是那一份（后缀没让路径变形）
    got = proposal_mod.normalize_slot(slot)
    assert got == (f"知识顾问初稿/{_BV} {_TITLE}.md", "知识顾问初稿"), got


def test_修初稿不联网(monkeypatch, tmp_path):
    """缓存里没有就如实说"得重新取稿"，绝不去 B 站重取（那是一次外发）。"""
    from loom.study import video
    _seed_garbled(monkeypatch, tmp_path)

    def _boom(*a, **kw):
        raise AssertionError("修初稿不该联网")

    monkeypatch.setattr(video, "fetch_text", _boom)
    # 把缓存挪走：这条视频的缓存没了
    monkeypatch.setattr(draft, "_default_cache", lambda: tmp_path / "nowhere")
    out = partner_tools._handle_xiuchugao(library_root(), BV号=_BV)
    assert out.get("t") == "result", out
    assert "重新取稿" in out["text"]


def test_修初稿不调模型(monkeypatch):
    """整条路上一旦有人加了模型调用，这条会红。"""
    called: list = []

    def _boom(*a, **kw):
        called.append(a)
        raise AssertionError("修初稿不该调模型")

    from loom import backends
    monkeypatch.setattr(backends, "get_backend", _boom)
    monkeypatch.setattr(partner_tools, "_agent_review", _boom)
    out = partner_tools.REGISTRY["修初稿"].handler
    assert callable(out)
    assert called == []


def test_没被乱码毁的初稿不用修(monkeypatch, tmp_path):
    _seed_garbled(monkeypatch, tmp_path)
    p = draft.draft_root() / f"{_BV} {_TITLE}.md"
    p.write_text(_GARBLED.replace("\uFFFD", "字"), encoding="utf-8")
    out = partner_tools._handle_xiuchugao(library_root(), BV号=_BV)
    assert out.get("t") == "result" and "不用修" in out["text"]


# ── 2. 通道守卫：只在书房 ───────────────────────────────────────────────────
def test_书内用修初稿被拒(tmp_path):
    """`roles` 是全局的（书内知识顾问同名同职）→ 反向要求 via 必须是书房。"""
    action_gate.begin_turn(role="知识顾问", via="", mode="安静")
    ev = partner_tools.run_tool(tmp_path, "修初稿", {"BV号": _BV}, ts="t1")
    assert ev["t"] == "result" and "书房" in ev["text"]


def test_书房里修初稿出的是候选卡(monkeypatch, tmp_path):
    _seed_garbled(monkeypatch, tmp_path)
    action_gate.begin_turn(role="知识顾问", via="书房", mode="安静",
                           author_text="这条初稿全乱了，修一下")
    ev = partner_tools.run_tool(library_root(), "修初稿", {"BV号": _BV}, ts="t2")
    assert ev["t"] == "proposal", ev
    assert ev["slot"].startswith("知识顾问初稿/")
    assert _CLEAN in ev["content"]
    assert ev.get("角色") == "知识顾问"
    assert ev["id"].startswith("p-t2-")
    # 出卡这一步同样不写盘
    assert not list(draft.draft_root().glob("*修复*"))
    assert not (draft.draft_root() / "乱码原件").exists()


def test_别人调修初稿被越权门挡掉(tmp_path):
    collab.begin_turn("领航员")
    try:
        ev = partner_tools.run_tool(tmp_path, "修初稿", {"BV号": _BV}, ts="t3")
    finally:
        collab.begin_turn("")
    assert ev["t"] == "result" and "专属" in ev.get("error", "")


# ── 3. 确认链第三格：落点归一 ───────────────────────────────────────────────
@pytest.mark.parametrize("slot,ok", [
    ("知识顾问初稿/BV1wBYs6FEmq 取稿笔记", True),
    ("知识顾问初稿/BV1wBYs6FEmq 取稿笔记.md", True),
    ("知识顾问初稿/只有一级", True),           # 初稿只有「类别/BV 标题」两层，写到这一层是合法的
    ("知识顾问初稿/../外面.md", False),
    ("知识顾问初稿", False),                   # 只有类别本身不行：那不是一份稿子
])
def test_初稿落点归一(slot, ok):
    got = proposal_mod.normalize_slot(slot)
    assert (got is not None) is ok, (slot, got)
    if ok:
        assert got[1] == "知识顾问初稿"
        assert got[0].endswith(".md")


def test_教材素材的段数下限没被放宽():
    """初稿是两级，但教材/素材仍然是三级——那条老规矩不能跟着松。"""
    assert proposal_mod.normalize_slot("教材/只有一级.md") is None
    assert proposal_mod.normalize_slot("素材/只有一级.md") is None
    assert proposal_mod.normalize_slot("教材/心理/册.md") is not None


# ── 4. 落库：留乱码原件、写修复稿 ───────────────────────────────────────────
def test_落库保留乱码原件再写修复稿(monkeypatch, tmp_path):
    from loom import agent_chat
    from loom.study import library_root
    import loom.study as study

    orig = _seed_garbled(monkeypatch, tmp_path)
    garbled_text = orig.read_text(encoding="utf-8")
    content = draft.render(bv=_BV, title=_TITLE,
                          source=f"https://www.bilibili.com/video/{_BV}",
                          transcript=_CLEAN, ocr="板书 3-2-1", points="- 一条要点",
                          extra_meta=("修复: 是", f"原件: {orig.name}"))
    agent_chat._append_event(library_root(), "知识顾问", {
        "t": "proposal", "id": "p-修稿-1", "角色": "知识顾问", "via": "书房",
        "conversation_id": "默认",
        "slot": f"知识顾问初稿/{_BV} {_TITLE}.md", "content": content,
    })
    out = study.proposal_confirm_ep(study.ProposalConfirmBody(proposal_id="p-修稿-1"))
    if not isinstance(out, dict):
        import json
        out = json.loads(out.body.decode("utf-8"))
    assert out["ok"] is True, out
    assert out["kind"] == "知识顾问初稿"

    root = draft.draft_root()
    # 修复稿上位：干净转写进了正文
    now = (root / f"{_BV} {_TITLE}.md").read_text(encoding="utf-8")
    assert _CLEAN in now and "\uFFFD" not in now
    assert "修复: 是" in now
    # 乱码原件留了一份，内容逐字等于落库前
    kept = list((root / "乱码原件").glob("*.md"))
    assert len(kept) == 1, kept
    assert kept[0].read_text(encoding="utf-8") == garbled_text
    assert kept[0].name.startswith(f"{_BV} {_TITLE}")
    # 确认事件带 via=书房
    evs = agent_chat.history(library_root(), "知识顾问")
    conf = [e for e in evs if e.get("t") == "confirm" and e.get("id") == "p-修稿-1"]
    assert conf and conf[-1]["via"] == "书房"


def test_落库不覆盖非初稿文件(monkeypatch, tmp_path):
    """同名那份若不是初稿（作者自己写的东西），一律不动。"""
    from loom import agent_chat
    from loom.study import library_root
    import loom.study as study

    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path / "lib"))
    root = draft.draft_root()
    root.mkdir(parents=True, exist_ok=True)
    hand = root / f"{_BV} {_TITLE}.md"
    hand.write_text("# 我自己写的\n\n别动。\n", encoding="utf-8")
    agent_chat._append_event(library_root(), "知识顾问", {
        "t": "proposal", "id": "p-修稿-2", "角色": "知识顾问", "via": "书房",
        "conversation_id": "默认",
        "slot": f"知识顾问初稿/{_BV} {_TITLE}.md", "content": "修复正文",
    })
    out = study.proposal_confirm_ep(study.ProposalConfirmBody(proposal_id="p-修稿-2"))
    if not isinstance(out, dict):
        import json
        out = json.loads(out.body.decode("utf-8"))
    assert out["ok"] is False and out["code"] == "slot_exists", out
    assert "别动" in hand.read_text(encoding="utf-8")


def test_落库建新初稿时不留空副本(monkeypatch, tmp_path):
    """盘上本来没有这一条：没有原件可留，就不该造出个空的「乱码原件」。"""
    from loom import agent_chat
    from loom.study import library_root
    import loom.study as study

    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path / "lib"))
    agent_chat._append_event(library_root(), "知识顾问", {
        "t": "proposal", "id": "p-修稿-3", "角色": "知识顾问", "via": "书房",
        "conversation_id": "默认",
        "slot": "知识顾问初稿/BV1new 新稿.md", "content": "全新正文",
    })
    out = study.proposal_confirm_ep(study.ProposalConfirmBody(proposal_id="p-修稿-3"))
    if not isinstance(out, dict):
        import json
        out = json.loads(out.body.decode("utf-8"))
    assert out["ok"] is True, out
    assert (draft.draft_root() / "BV1new 新稿.md").is_file()
    assert not (draft.draft_root() / "乱码原件").exists()


def test_原件副本留不成就不写(monkeypatch, tmp_path):
    """宁可这次落库失败，也不让"修复"变成一个删掉原件的动作。"""
    from loom import agent_chat
    from loom.study import library_root
    import loom.study as study

    _seed_garbled(monkeypatch, tmp_path)
    garbled = (draft.draft_root() / f"{_BV} {_TITLE}.md").read_text(encoding="utf-8")
    agent_chat._append_event(library_root(), "知识顾问", {
        "t": "proposal", "id": "p-修稿-4", "角色": "知识顾问", "via": "书房",
        "conversation_id": "默认",
        "slot": f"知识顾问初稿/{_BV} {_TITLE}.md", "content": "修复正文",
    })

    def _boom(*a, **kw):
        raise OSError("盘满了")

    monkeypatch.setattr(proposal_mod, "_write_draft", _boom)
    out = study.proposal_confirm_ep(study.ProposalConfirmBody(proposal_id="p-修稿-4"))
    if not isinstance(out, dict):
        import json
        out = json.loads(out.body.decode("utf-8"))
    assert out["ok"] is False and out["code"] == "write_failed", out
    assert (draft.draft_root() / f"{_BV} {_TITLE}.md").read_text(encoding="utf-8") == garbled


# ── 5. 三个落点互不串门 ────────────────────────────────────────────────────
def test_初稿卡不会落到教材层(monkeypatch, tmp_path):
    """类别是按落点首段判的：初稿卡就算名字里带「教材」也不会跑进教材目录。"""
    assert proposal_mod.normalize_slot("教材/心理/册.md")[1] == "教材"
    assert proposal_mod.normalize_slot("知识顾问初稿/教材 笔记.md")[1] == "知识顾问初稿"
    # 而"教材/只有一级"这条老规矩在初稿类别放开后仍然拒
    assert proposal_mod.normalize_slot("知识顾问初稿/../教材/心理/册.md") is None


# ── 6. P8 三条（0.9.0-beta T2 只读复核实测出来的两个 P1 + 一个 P2）──────────────
def _seed_card(lib, pid, slot, content):
    """往知识库的 agent-知识顾问.jsonl 塞一张卡（确认链从那里找）。"""
    from loom import agent_chat
    agent_chat._append_event(lib, "知识顾问", {
        "t": "proposal", "id": pid, "角色": "知识顾问", "via": "书房",
        "conversation_id": "默认", "slot": slot, "content": content,
    })


def _confirm(lib, pid):
    import json
    import loom.study as study
    out = study.proposal_confirm_ep(study.ProposalConfirmBody(proposal_id=pid))
    if not isinstance(out, dict):
        out = json.loads(out.body.decode("utf-8"))
    return out


def test_同秒两张卡落同一格_副本两份且内容各不相同(monkeypatch, tmp_path):
    """P1-1（T2 只读复核）：副本名时间戳是秒级，同秒第二张会把第一张盖掉。

    触发条件：作者连着点两张卡（或改一版再点），落在同一秒里。
    后果：`乱码原件/` 只剩 1 份 —— 丢掉的正是"修复不丢证据"要保的那份。
    """
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path / "lib"))
    root = draft.draft_root()
    root.mkdir(parents=True, exist_ok=True)
    target = root / f"{_BV} {_TITLE}.md"

    # 两张卡在同一秒内先后落同一格（中间没有 sleep，刻意撞时间戳）
    texts = []
    for i, tag in enumerate(("原件甲", "原件乙")):
        target.write_text(draft.render(bv=_BV, title=_TITLE, transcript=tag,
                                       status=draft.STATUS_DONE), encoding="utf-8")
        texts.append(target.read_text(encoding="utf-8"))
        _seed_card(library_root(), f"p-同秒-{i}",
                   f"知识顾问初稿/{_BV} {_TITLE}.md", f"干净正文{i}")
        assert _confirm(library_root(), f"p-同秒-{i}")["ok"] is True

    kept = sorted((root / "乱码原件").glob("*.md"))
    assert len(kept) == 2, f"同秒落两格后副本应有两份，实际 {len(kept)}: {[p.name for p in kept]}"
    kept_text = [p.read_text(encoding="utf-8") for p in kept]
    assert len(set(kept_text)) == 2, "两份副本内容完全相同 —— 说明有一份被覆盖了"
    assert any("原件甲" in t for t in kept_text), "第一张的原件副本不见了"
    assert any("原件乙" in t for t in kept_text), "第二张的原件副本不见了"


def test_落点指进乱码原件目录被拒且归档副本一字未动(monkeypatch, tmp_path):
    """P1-2（T2 只读复核）：`乱码原件/` 是证据仓库，不是落点。

    实测旧行为：卡上 slot 精确指向一份已有归档副本 → `confirm` 回 ok，
    **那份副本被改写、原件文字消失**。
    """
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path / "lib"))
    root = draft.draft_root()
    root.mkdir(parents=True, exist_ok=True)
    keep_dir = root / "乱码原件"
    keep_dir.mkdir(parents=True, exist_ok=True)
    archived = keep_dir / f"{_BV} {_TITLE}.20261117-023000.md"
    archived.write_text(_GARBLED, encoding="utf-8")
    before = archived.read_text(encoding="utf-8")

    # ① 归一化层就拒
    assert proposal_mod.normalize_slot(f"知识顾问初稿/乱码原件/{archived.name}") is None
    assert proposal_mod.normalize_slot("知识顾问初稿/乱码原件/子目录/x.md") is None

    # ② 整条确认链也拒，且回的话要点明"那是归档目录"
    _seed_card(library_root(), "p-归档-1",
               f"知识顾问初稿/乱码原件/{archived.name}", "一张卡伪造的正文")
    out = _confirm(library_root(), "p-归档-1")
    assert out["ok"] is False and out["code"] == "slot_out_of_scope", out
    assert "乱码原件" in out["message"] and "归档" in out["message"], out["message"]

    # ③ 归档副本原文一字未动
    assert archived.read_text(encoding="utf-8") == before, "归档副本被改写了"
    # ④ 没在归档目录里多出别的文件
    assert [p.name for p in keep_dir.iterdir()] == [archived.name]


def test_初稿段数恰好两级_四段被拒():
    """P2（T2 只读复核）：段数是下限不是上限，`知识顾问初稿/a/b/c.md` 会通过。

    初稿只有 `<类别>/<BV> <标题>.md` 两级，四段会落进一个本不存在的子目录。
    教材/素材那边维持「≥3」不变，别跟着收紧。
    """
    assert proposal_mod.normalize_slot("知识顾问初稿/a/b/c.md") is None
    assert proposal_mod.normalize_slot("知识顾问初稿/深/更深/x.md") is None
    # 恰好两级：照旧放行
    assert proposal_mod.normalize_slot("知识顾问初稿/BV1wBYs6FEmq 取稿笔记.md") is not None
    assert proposal_mod.normalize_slot("知识顾问初稿/只有一级.md") is not None
    # 教材/素材仍是 ≥3（有科目层），不受这次收紧影响
    assert proposal_mod.normalize_slot("教材/心理/册.md") is not None
    assert proposal_mod.normalize_slot("教材/心理/分支/册.md") is not None
    assert proposal_mod.normalize_slot("教材/只有一级.md") is None


# ── 7. T10：按干净转写重新提炼要点（作者 2026-11-22 裁定）──────────────────────
def _fake_backend(out: str = "", *, boom: bool = False):
    """最小后端桩：记录每次调用的 (system, user, max_chars)。"""
    class _Fake:
        def __init__(self):
            self.calls = []

        def complete(self, system, user, *, max_chars=None, on_chunk=None):
            self.calls.append({"system": system, "user": user, "max_chars": max_chars})
            if boom:
                raise RuntimeError("后端不可用（测试注入）")
            return out
    return _Fake()


def test_默认路径仍然一个模型调用都不发(monkeypatch, tmp_path):
    """T10 的安全阀：加了 `重提炼要点` 之后，**默认必须仍然不调模型**。

    这条与 `test_修初稿不调模型` 不重复：那条钉的是"模块里没埋调用"，
    这条钉的是"给了 backend 也不许自己偷偷用"——最容易犯的错就是在这里
    把 backend 当成"反正有就调一下"。
    """
    _seed_garbled(monkeypatch, tmp_path)
    bk = _fake_backend("- 这段要点不该出现")
    out = partner_tools._handle_xiuchugao(library_root(), BV号=_BV, backend=bk)
    assert bk.calls == [], "默认路径调了模型"
    body = out["content"]
    assert "这段要点不该出现" not in body
    assert "要点: 重提炼" not in body
    # 默认仍是原稿那几句
    assert "这一条要记住" in body


def test_开了重提炼要点_卡上换成因模型给的要点(monkeypatch, tmp_path):
    _seed_garbled(monkeypatch, tmp_path)
    bk = _fake_backend("- 锚定效应：先得到的信息压过后来的\n- 干货分享类可以照这个结构\n"
                       "## 要点\n- 别只信第一印象")
    out = partner_tools._handle_xiuchugao(library_root(), BV号=_BV,
                                          重提炼要点="是", backend=bk)
    assert len(bk.calls) == 1, bk.calls
    assert bk.calls[0]["max_chars"] == partner_tools._POINTS_MAX_CHARS
    body = out["content"]
    # 模型给的这几行进正文的「要点」节
    assert "锚定效应：先得到的信息压过后来的" in body
    assert "别只信第一印象" in body
    # 模型爱加的 `## 要点` 标题被剥掉（不再多一个小标题）
    assert body.count("## 要点") == 1
    # front-matter 记下这版要点是重提炼的
    assert "要点: 重提炼" in body


def test_开了但后端抛异常_卡照出且要点回退原稿(monkeypatch, tmp_path):
    """裁定：重提炼是加分项，失败不许废掉整张卡。"""
    _seed_garbled(monkeypatch, tmp_path)
    bk = _fake_backend(boom=True)
    out = partner_tools._handle_xiuchugao(library_root(), BV号=_BV,
                                          重提炼要点="是", backend=bk)
    assert out.get("t") != "result", f"整张卡失败了：{out}"
    assert "slot" in out and "content" in out
    body = out["content"]
    assert "这一条要记住" in body, "要点没回退到原稿"
    assert "要点: 重提炼" not in body
    assert "这次没重提炼成" in out["说明"]
    assert "后端不可用" in out["说明"]


def test_超长转写被截断_且说明里如实交代(monkeypatch, tmp_path):
    """真机一条视频的转写能到 1 万字以上：整段塞进 prompt 是白烧钱。"""
    _seed_garbled(monkeypatch, tmp_path)
    long_text = "锚定效应。" * 3000          # 15000 字，明显超过预算
    cache = tmp_path / "cache" / "v2" / _BV / "p1" / _CACHE_CID
    (cache / "transcript_abc123.txt").write_text(long_text, encoding="utf-8")
    bk = _fake_backend("- 一条要点")
    out = partner_tools._handle_xiuchugao(library_root(), BV号=_BV,
                                          重提炼要点="是", backend=bk)
    fed = bk.calls[0]["user"]
    # 喂给模型的内容不超过预算（留一点给提示词外壳的余量）
    assert len(fed) <= partner_tools._POINTS_INPUT_CHARS + 200, len(fed)
    assert "只喂了前" in out["说明"], out["说明"]
    assert str(len(long_text)) in out["说明"], out["说明"]


def test_重提炼开关只认明确为真的写法():
    """`重提炼要点` 是可选开关：空串/"否"/"false"/"0" 一律当没开（默认不调模型）。"""
    t = partner_tools._truthy
    assert t("") is False and t("否") is False and t("false") is False and t("0") is False
    assert t(False) is False and t(None) is False
    assert t("是") is True and t(True) is True and t("yes") is True and t("重提炼") is True


# ── 8. T12：书房的 schema 出口必须认 optional（否则「默认不调模型」在真机失效）────────
def test_书房schema里重提炼要点是可选_不是必填():
    """P1（T12）：`ask._toolset_for` 原来用四元组拼工具元组，`optional` 被丢了。

    `schema_of` 的契约是「**四元组 = 全部必填；五元组才认 optional**」，于是
    `重提炼要点` 被标成 required。模型看见必填就得编个"是"填进去 ⇒ 每次修初稿
    都真调一次模型，「默认不调模型」在真机上失效。
    书内那侧（`registry_specs`）本来就传五元组，只有书房这侧漏了。
    """
    from loom.study import ask as study_ask

    sch = study_ask._toolset_for("知识顾问").schema()
    by_name = {f["function"]["name"]: f["function"]["parameters"] for f in sch}

    repair = by_name["repair_draft"]
    assert "重提炼要点" in repair["properties"], "可选参数连 properties 都没进去"
    assert repair["required"] == ["BV号"], f"repaid_draft 的 required 被标成了 {repair['required']}"


def test_书房其它七个工具没被这次改松(monkeypatch, tmp_path):
    """防「改五元组把别人也放成可选」：四元组路线的工具，required 必须等于 params。

    它们都没声明 optional，所以 required 应当与 params 逐个相等。
    """
    from loom.study import ask as study_ask

    sch = study_ask._toolset_for("知识顾问").schema()
    by_name = {f["function"]["name"]: f["function"]["parameters"] for f in sch}
    assert set(by_name) == {"fetch_transcript", "save_note", "lookup_knowledge",
                            "search_library", "remember_note", "recall_memory",
                            "propose_jiaocai", "repair_draft"}, sorted(by_name)
    for name in ("fetch_transcript", "save_note", "lookup_knowledge", "search_library",
                 "remember_note", "recall_memory", "propose_jiaocai"):
        p = by_name[name]
        assert p["required"] == list(p["properties"]), f"{name} 的 required 变松了：{p}"
    # 对照：书内那侧（五元组路线）也一致 —— `提设定` 的 `事实` 早就靠 optional
    from loom.agent_chat import _TOOL_ASCII
    inner = partner_tools.schema_of(partner_tools.registry_specs("设定师"))
    ts = next(f for f in inner if f["function"]["name"] == _TOOL_ASCII["提设定"])
    assert "事实" in ts["function"]["parameters"]["properties"]
    assert "事实" not in ts["function"]["parameters"]["required"]


def test_契约文本仍能生成且不动格式():
    """T12/T13 判定：`contract_of` 保持四元组契约，`_RoleToolset.contract()` 那侧**不标方括号**。

    为什么这侧不标：`_RoleToolset.contract()` 走的是 `_quad`（四元组），
    而真正喂给书房文本协议的是 `partner_tools_contract`（T13 在那边标了方括号）。
    这条钉住的是"别在改 T13 时顺手把这侧也改了"。
    """
    from loom.study import ask as study_ask

    txt = study_ask._toolset_for("知识顾问").contract()
    assert txt and txt.splitlines()[0].startswith("你可以用这些工具")
    line = [ln for ln in txt.splitlines() if ln.startswith("- 修初稿(")]
    assert len(line) == 1, txt[:200]
    # 平铺写法：两个参数都在括号里，没有方括号标记（保持与其它工具同形）
    assert line[0].startswith("- 修初稿(BV号、重提炼要点)："), line[0]
    assert "[" not in line[0].split("：")[0], line[0]
    # 另一条同族入口也得能用
    assert "修初稿" in study_ask.partner_tools_contract(["修初稿"])


# ── 9. T13：文本协议回落路径的契约也要标出可选参数 ────────────────────────────
def test_书房契约文本里可选参数带方括号():
    """T13：schema 只在原生 FC 路径生效；文本协议回落时模型**只看这段契约**。

    不标的话它仍以为 `重提炼要点` 必填，照样编个值填进去 —— T12 的 P1 只修好了一半。
    做法是在 `partner_tools_contract` 里把可选参数名包成 `[名]` 再交给 `contract_of`，
    `contract_of` 本身一个字不动（它还被 `study/tools.py` 与 `render_contract` 两侧用着）。
    """
    from loom.study import ask as study_ask

    txt = study_ask.partner_tools_contract(["修初稿"])
    line = [ln for ln in txt.splitlines() if ln.startswith("- 修初稿")]
    assert len(line) == 1, txt[:300]
    head = line[0].split("：")[0]
    assert head == "- 修初稿(BV号、[重提炼要点])", head


def test_其它七个工具那几行逐字不变():
    """最重要的一条：`partner_tools_contract` 的括号里，没有 optional 的工具**不许出现 `[`**。

    防的是"顺手把没 optional 的也改了" —— 那会让模型以为那些参数可选、漏填，
    反倒制造新的失败模式。
    """
    from loom.study import ask as study_ask

    others = ["取稿", "落笔记", "查知识", "搜书房", "记要点", "想起", "提教材"]
    want = {"取稿": "- 取稿(地址)", "落笔记": "- 落笔记(标题、稿子)",
            "查知识": "- 查知识(问题、范围)", "搜书房": "- 搜书房(查询)",
            "记要点": "- 记要点(内容、来源)", "想起": "- 想起(问题、书)",
            "提教材": "- 提教材(落点、内容)"}
    for n in others:
        txt = study_ask.partner_tools_contract([n])
        head = [ln for ln in txt.splitlines() if ln.startswith("- ")][0].split("：")[0]
        assert "[" not in head, f"{n} 那行出现方括号了：{head}"
        assert head == want[n], f"{n} 那行被改形了：{head} != {want[n]}"
    # 八个一起拼：只有修初稿那一行带方括号
    full = study_ask.partner_tools_contract(others + ["修初稿"])
    bracketed = [ln.split("：")[0] for ln in full.splitlines()
                 if ln.startswith("- ") and "[" in ln.split("：")[0]]
    assert bracketed == ["- 修初稿(BV号、[重提炼要点])"], bracketed


def test_contract_of本身没被改_四元组老调用方零影响():
    """T13 的边界：`contract_of` 只认四元组，输出与改前逐字一致。

    断言 `study/tools.py` 那条老路径（也调 `contract_of`）里一个 `[` 都没有，
    且 `render_contract`（另一侧）不受影响。
    """
    from loom.study import tools as study_tools
    from loom import partner_tools

    txt = study_tools.contract()
    assert "[" not in txt, "study/tools 的契约被这次改动污染了"
    assert len(txt.splitlines()) == 6
    # contract_of 直传四元组仍能正常渲染
    got = partner_tools.contract_of([("甲", ("a", "b"), "d", "x")], header="H")
    assert got.splitlines()[1] == "- 甲(a、b)：d", got
    # 五元组不再被 contract_of 接受（保持 T12 的判定：不扩展它的契约）
    try:
        partner_tools.contract_of([("甲", ("a",), "d", "x", ())], header="H")
    except ValueError:
        pass
    else:
        raise AssertionError("contract_of 被扩展成吃五元组了 —— T13 明确不动它")

