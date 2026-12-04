import hashlib
from loom import partner_context
from loom.partner_context import assemble, env_snapshot


def _sha(s): return hashlib.sha256(s.encode()).hexdigest()[:12]


def test_prefix_stable_when_files_unchanged(project):
    s1, _ = assemble(project, [])
    s2, _ = assemble(project, [{"t": "user", "text": "hi", "ts": "x"}])
    assert _sha(s1) == _sha(s2)      # 对话尾变,前缀不变


def test_prefix_changes_when_persona_edited(project):
    s1, _ = assemble(project, [])
    p = project / "agents/领航员.md"
    p.write_text(p.read_text(encoding="utf-8") + "\n补一句人设\n", encoding="utf-8")
    s2, _ = assemble(project, [])
    assert _sha(s1) != _sha(s2)      # 人设改了前缀变(立即生效)


def test_env_snapshot_has_gate_and_bounded(project):
    snap = env_snapshot(project)
    assert "立项" in snap and "未填" in snap
    assert len(snap) <= 500          # ≤400字硬约束留余量


def test_body_change_only_touches_suffix(project):
    s1, u1 = assemble(project, [])
    (project / "外置大脑/设定集/10-世界观/金手指.md").write_text("# 金手指\n\n吞噬万物\n", encoding="utf-8")
    s2, u2 = assemble(project, [])
    assert _sha(s1) == _sha(s2)      # 前缀不含正文/外置大脑明细


def test_snapshot_current_stage_unfilled_slots_carry_hint(project):
    # 当前工作段(新书=立项)未填槽带 hint,让模型知道每格含义;预算守 partner_context._SNAPSHOT_MAX
    # (bug1a 后从 400 放宽到 600:多带一行「立项已定」的已填值),门禁信息不丢
    snap = env_snapshot(project)
    assert "分区" in snap
    assert "不是平台" in snap        # 分区 hint 的关键字眼透出来了
    assert len(snap) <= 600


def test_snapshot_surfaces_filled_立项_values(project):
    # bug1a:已填的立项值(平台/分区…)必须进上下文,否则模型把已定说成空白(真实事故)
    card = project / "外置大脑/设定集/00-立项.md"
    card.write_text(
        "# 立项卡\n\n平台:番茄\n\n## 分区\n轻小说·衍生同人（对标《龙族》粉丝向）\n\n"
        "## 题材\n(占位示例:重生流)\n\n## 对标意图\n\n## 为什么选它\n",
        encoding="utf-8")
    snap = env_snapshot(project)
    assert "立项已定" in snap          # 有「已定」段
    assert "番茄" in snap              # 已填的平台值透进快照
    assert "衍生同人" in snap          # 已填的分区值也透进
    _, user = assemble(project, [])
    assert "番茄" in user              # assemble 的 user 段(模型实际读到的现状)含已填值
    assert "门禁" in snap or "未填" in snap


def test_snapshot_keeps_gate_even_with_long_idea(project):
    from loom.config import load_config, save_config
    cfg = load_config(project); cfg.idea = "设" * 450; save_config(project, cfg)
    snap = env_snapshot(project)
    assert len(snap) <= 600   # 硬约束兜底(bug1a 后放宽到 600 容「立项已定」)
    assert "门禁" in snap or "未填" in snap or "立项" in snap   # 门禁信息没被长idea挤没


# ── T-17 老书副本（0.9.0-beta I-1/I-2）：行为改动必须靠**代码注入**才全书生效 ────────
def test_老书自己的领航员副本也能拿到统一抬头(project):
    """老书书内有 `agents/领航员.md` 副本，改出厂模板碰不到它 ⇒ 抬头与称呼规矩只能靠注入。"""
    legacy = project / "agents" / "领航员.md"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    legacy.write_text("# 领航员\n\n你负责引导作者。提到作者时按老写法。\n\n## 说话方式\n把作者当第三人称说。\n",
                      encoding="utf-8")

    system, _user = partner_context.assemble(project, [])
    assert partner_context.SOURCE_HEADER_MARK in system, "老书副本场景下统一抬头没注入"
    assert "一律用「你」" in system, "称呼硬规矩没注入"
    assert "开发者" not in system, "抬头里出现了禁用词"
    # 幂等：拼两次不该出现两份
    assert system.count(partner_context.SOURCE_HEADER_MARK) == 1


def test_抬头插在人设之后(project):
    """插在**人设之后、第一个非人设块之前**：抬头必须出现在工具契约/skills 索引之前。"""
    system, _u = partner_context.assemble(project, [])
    head = system.index(partner_context.SOURCE_HEADER_MARK)
    for later in ("## Tools", "## 技能", "用:"):
        pos = system.find(later)
        if pos >= 0:
            assert head < pos, f"抬头被插到了 {later} 后面"


def test_智库通道也注入抬头(project):
    """两条 system 拼装链各写一份会漂——所以两处都调同一个函数。这里验智库那条。"""
    from loom import agent_chat
    from conftest import FakeBackend
    seen: list[str] = []

    def _responder(system, user):
        seen.append(system)
        return "好的。"

    agent_chat.run_turn(project, "设定师", "随便聊聊", FakeBackend(_responder),
                        emit=lambda e: None, ts="t-hdr", protocol="text")
    assert seen, "后端一次都没被调用，用例失去意义"
    assert partner_context.SOURCE_HEADER_MARK in seen[0]
    assert "一律用「你」" in seen[0]
    assert "开发者" not in seen[0]

