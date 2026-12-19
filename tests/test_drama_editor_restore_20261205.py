"""剧作模式恢复「责任编辑」（ADR-091-016）的回归测试。

背景：2026-11-03 上线的剧作模式把 `_skip_roles` 设成 {"责任编辑", "润色师"}，
连带跳过了一个**单章唯一的质量检查环节**（OOC / 设定漂移 / 逻辑漏洞 / 物品与
时间连续性四项此前完全没人查）。作者 2026-12-05 认定这是疏忽，改为只跳润色师。

同时查出两个既有缺陷，一并锁死：
  C1  `drama` 形参自 2026-11-03 就存在，但两个调用点**从未传过** ⇒ 写手的剧本体
      prompt 分支从上线起没生效过，剧作模式一直在用小说口径。
  C3  `gate_rounds>=2` 会触发 REVISE_* 回炉，那是小说写手身份的去改写路径 ⇒
      剧作模式必须钳到 ≤1，否则剧本会被"改好"成小说。

这五条测的是**契约**，不是实现细节：改实现可以，但这几条不该变。
改动前 tests/ 里 `剧作` 与 `_skip_roles` 命中数均为 0 —— 所以上面那个 bug 活了两个月。
"""
import pytest

from loom import agents, gates
from loom.agents import PIPELINE, _build_user_prompt, Agent
from loom.config import Config


# ── 夹具：一份最小的剧本体正文 ──────────────────────────────────────────
SCRIPT = """△ 场景1 - 内景 - 咖啡馆 - 日
顾明：别跟着我。
(他停下来，没回头)
林夏：我没跟着你。
△ 场景2 - 外景 - 街角 - 夜
(雨开始下大了)
"""

NOVEL = "顾明站在门口，雨水顺着屋檐落下来，他没有回头。"


def _agent(role="写手", produces="本章初稿"):
    # Agent 的签名是 (name, reads, reads_first_chapter, produces, system_prompt)——
    # 没有 role/priority 字段；role 是调用方另存的，这里只用得上 name/produces。
    return Agent(name=role, produces=produces, system_prompt="", reads=[])


def _prompt(**kw):
    """直接打 `_build_user_prompt`，绕开流水线取最少的耦合。"""
    base = dict(chapter_n=1, role="写手", agent=_agent(), knowledge="", prev="",
                workspace=[], hardfacts="")
    base.update(kw)
    return _build_user_prompt(**base)


# ── T1：剧作模式下 _skip_roles 只含润色师 ────────────────────────────────
def test_t1_drama_skip_roles_excludes_editor(tmp_path, monkeypatch):
    """剧作模式必须让责任编辑跑起来，只跳润色师。

    这是 ADR-091-016 的核心裁定。若有人把「责任编辑」加回 _skip_roles，
    剧作模式就退回「写手交完直接当终稿」的老样子。
    """
    seen: list[str] = []

    def fake_agent_complete(self, system_prompt, user_prompt, **kwargs):
        seen.append(user_prompt[:200])
        return "产出"

    monkeypatch.setattr(agents.Agent, "complete", fake_agent_complete, raising=False)
    monkeypatch.setattr("loom.backends.OpenAICompatBackend.complete",
                        fake_agent_complete, raising=False)

    cfg = Config(title="测试", writing_mode="剧作")
    # 只关心 _skip_roles 的取值，不真跑整条流水线
    # 用源码级断言：读函数体里对 __drama__ 的处理，确保两棒的集合正确。
    import inspect
    src = inspect.getsource(agents.run_pipeline)
    # 剧作分支必须赋值 {"润色师"}；不允许出现 {"责任编辑", "润色师"}
    assert '_skip_roles = {"润色师"}' in src, (
        "剧作模式的 _skip_roles 必须只含润色师（ADR-091-016）")
    assert '{"责任编辑", "润色师"}' not in src, (
        "剧作模式不得再跳过责任编辑——它是单章唯一的质量检查环节")


# ── T2：drama=True 时写手 prompt 含剧本格式指令（防 C1 回归）────────────
def test_t2_drama_writer_prompt_has_script_format():
    """drama=True 时写手应收到剧本格式指令。

    ⚠️ 这条是**最关键的防回归**：C1 那个缺陷（drama 从未被传）如果有这条测试，
    2026-11-03 当天就会红，活不过一天。
    """
    out = _prompt(drama=True)
    assert "分镜剧本" in out, "drama=True 必须让写手产出分镜剧本"
    # 剧本三件套的格式指令必须逐条在
    assert "△" in out, "缺场景标题行格式"
    assert "场景标题行" in out
    assert "对白" in out
    assert "括号" in out, "缺动作指示格式"


def test_t2b_drama_only_affects_writer():
    """drama=True 只对写手生效；别的角色不该拿到剧本指令（防止误伤细纲三棒）。"""
    writer_out = _prompt(role="写手", drama=True)
    other_out = _prompt(role="章节细纲师", agent=_agent("章节细纲师", "本章细纲"),
                        drama=True)
    assert "分镜剧本" in writer_out
    assert "分镜剧本" not in other_out, "剧本分支只该挂在写手身上"


# ── T3：小说模式行为一字不变（防串味）────────────────────────────────
def test_t3_novel_mode_unchanged():
    """drama 缺省 False 时，prompt 不得含任何剧本措辞。

    这是最容易被忽略的一条：加了剧本分支后，小说模式必须逐字保持原样。
    """
    out = _prompt(drama=False)
    assert "分镜剧本" not in out
    assert "△" not in out
    assert "场景标题行" not in out
    # 缺省调用（不传 drama）也必须是小说口径
    out_default = _prompt()
    assert "分镜剧本" not in out_default


# ── T4：质检 critics/revise 都有剧本分支 ─────────────────────────────
def test_t4_critic_and_revise_have_drama_branch():
    """CRITIC_质检 与 REVISE_质检 都必须写清剧本口径。

    - CRITIC 缺了 → 剧本会被判「整章没有任何爽点」= 假硬伤
    - REVISE 缺了 → gate_rounds>=2 时剧本被改写成小说体（跑得通但结果是错的）

    作者 2026-12-05 裁定走 B：两处都改，不只钳制。
    """
    for name in ("CRITIC_质检", "REVISE_质检"):
        txt = getattr(gates, name)
        assert "分镜剧本" in txt, f"{name} 缺剧本口径分支（ADR-091-016 / P2·P3）"
        assert "△" in txt, f"{name} 未说明剧本三件套"

    # CRITIC 必须保住的 5 类小说硬伤（剧本同样要查，不能被剧本分支冲掉）
    critic = gates.CRITIC_质检
    for kw in ("OOC", "设定漂移", "信息边界", "物品/状态连续性", "时间连续性"):
        assert kw in critic, f"CRITIC_质检 丢了「{kw}」——这五项剧本也全都要查"

    # REVISE 必须明确禁止改写体裁
    revise = gates.REVISE_质检
    assert "体裁不可改" in revise
    assert "不许加心理描写" in revise


# ── T5：责任编辑提示词含剧本口径与三件套禁区 ──────────────────────────
def test_t5_editor_template_has_script_section():
    """责任编辑的 md 模板必须有剧作模式段，且写清三条硬禁区。"""
    from loom import agent_api
    md = agent_api._template_text("责任编辑") if hasattr(agent_api, "_template_text") else None
    if md is None:
        # 退回直接读模板文件
        from pathlib import Path
        import loom
        p = Path(loom.__file__).parent / "templates" / "agents" / "责任编辑.md"
        md = p.read_text(encoding="utf-8")

    assert "剧作模式" in md, "责任编辑模板缺剧作模式段（ADR-091-016 / P1）"
    assert "场次节奏" in md, "缺「场次节奏」——替代小说模式的「爽点」"
    assert "集尾钩子" in md, "缺「集尾钩子」——替代「章末钩子」"
    # 三条硬禁区
    assert "不许把 `人物名：对白` 改成" in md or "人物名：对白" in md
    assert "△" in md
    assert "括号动作" in md
    # 六项检查里前四项（剧本与小说共用）必须还在
    for kw in ("OOC", "设定漂移", "逻辑漏洞", "信息遗漏"):
        assert kw in md, f"责任编辑模板丢了「{kw}」——剧本模式同样要查"


# ── 附：drama 参数不得成为死代码 ────────────────────────────────────
def test_t6_drama_param_is_wired():
    """`drama=` 必须在 run_pipeline / regen_outline 两处调用点真的传出去。

    C1 的缺陷形态就是「形参存在、分支存在、但没人传」——静态可测。
    """
    import inspect
    for fn in (agents.run_pipeline, agents.regen_outline):
        src = inspect.getsource(fn)
        assert "drama=" in src, (
            f"{fn.__name__} 未把 drama 传给 _build_user_prompt（C1 回归）")
        assert 'writing_mode' in src and "剧作" in src, (
            f"{fn.__name__} 的 drama 应按 config.writing_mode 判定，不得硬编码")
