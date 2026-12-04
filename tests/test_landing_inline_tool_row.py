# -*- coding: utf-8 -*-
"""落盘提示必须按「工具调用」的样式进对话流（2026-11-16 需求确认）。

原状：点「落库」以后，界面上只有底部一条 `XXX 正在思考…`,
动作名是从请求 URL 里抠出来的（`/api/partner/confirm` → 显示成 `confirm`），
既看不出在落哪一格，也跟工具行的样式不一样。

现在：`partnerConfirm()` 往会话事件里塞一条合成 tool 事件（`_pending` → 旋转行，
`_done` → 静态行），并让 `jreq()` 跳过底部慢任务条（`noSlow`），避免两条提示同时闪。

这些是纯前端契约，没有浏览器也能守：用源码断言锁住四个钩子。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]     # = src/（本文件在 src/tests/ 下）
APP_JS = ROOT / "loom" / "webui" / "app.js"
STYLE_CSS = ROOT / "loom" / "webui" / "style.css"


def _app() -> str:
    return APP_JS.read_text(encoding="utf-8")


def test_jreq_supports_noslow():
    src = _app()
    assert "async function jreq(method, url, body, opts)" in src, "jreq 要多一个 opts 形参"
    assert "const skipSlow = !!(opts && opts.noSlow);" in src, "jreq 要认 opts.noSlow"
    # 三条收尾分支都必须跟着跳过，否则底部条会一直挂着
    assert src.count("if (!skipSlow) _slowEnd();") == 3, "jreq 的三处 _slowEnd 都要按 skipSlow 收尾"


def test_landing_verb_uses_tool_wording():
    src = _app()
    assert 'case "落库": return { active: "正在落库…"' in src, "落库要有工具同款三态文案"
    assert "落库没成功" in src


def test_partner_confirm_shows_inline_row_and_skips_bottom_strip():
    src = _app()
    start = src.index("async function partnerConfirm(")
    end = src.index("async function partnerNewThread(")
    body = src[start:end]
    assert 'name: "落库"' in body, "落库要生成一条合成 tool 事件"
    assert "_pending: true" in body, "在飞期间是活动态（旋转行）"
    assert '"/api/partner/confirm", { root, id }, { noSlow: true }' in body, "落库请求要跳过底部慢任务条"
    assert "finishLive(" in body and "✓ 已落库 → " in body, "成功后要收成静态行并带落点"


def test_renderer_handles_pending_and_done_synthetic_events():
    src = _app()
    start = src.index("function renderPartnerEvents(")
    end = src.index("function renderPartnerEvent(")
    body = src[start:end]
    assert "ev._pending" in body and "pcToolActive(ev)" in body
    assert "ev._done" in body and "pc-tool-done" in body


def test_tool_done_error_style_exists():
    css = STYLE_CSS.read_text(encoding="utf-8")
    assert ".pc-tool-done.err" in css, "落库失败那行要能标红"


# ── 同批改动的另一半：出厂模板里不许再有第二套工具格式 ──────────────────────
# 2026-11-16：模板里原来自带一段「调用格式（严格照抄）」+ `用:提设定` 示例，
# 与 partner_tools.render_contract() 渲染的 ```loom 契约并存 ⇒ 同一份提示词两套格式。
# 这段断言同时充当「下次打包必须带上这批修复」的守门人：CI 在发布副本里也跑 tests/。
LEAD_TEMPLATE = ROOT / "loom" / "templates" / "agents" / "领航员.md"


def test_出厂模板不再自带第二套工具格式():
    txt = LEAD_TEMPLATE.read_text(encoding="utf-8")
    assert "调用格式（严格照抄）" not in txt, "模板不许再手写格式示例（格式由 render_contract 单处渲染）"
    assert "用:提设定" not in txt, "旧文本协议示例不该出现在出厂模板里"
    assert "真实存在的槽位" in txt, "落点纪律要指向「看地基」列出的真实槽位"
