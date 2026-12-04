"""测试夹具:一个临时 loom 项目 + 可编程的假后端。"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from loom.scaffold import init as scaffold_init


@pytest.fixture(autouse=True)
def _restore_environ():
    """每个用例结束后把 `os.environ` 还原成用例开始前的样子。

    **为什么必须做**（验收与交付 2026-11-17 定位，需求方 07:3x 落到共用区）：
    `loom.config.load_config()` 里有两次 `load_dotenv(override=True)`（`config.py:159-160`），
    它把 `~/.loom/.env` 与项目 `.env` **直接写进进程** `os.environ`。`monkeypatch` 只管
    它自己设的键，管不了这个 ⇒ 一次读配置就把真 key 漏给后面**所有**测试，
    `routes.get_backend_for()` 于是能构造出真后端，测试静默变成"出去打真端点"：
    - `test_night7_interleave` 在全量里偏绿、单跑就红，根因就是这条漏 key；
    - 审查那次抓到的一条真 401，也是同源。

    放在 autouse 而不是逐个文件里：漏点是**共用的**（任何测试读一次配置就漏），
    只收"已知的两个漏点"等于等下一次漏。
    """
    before = dict(os.environ)
    yield
    for key in [k for k in os.environ if k not in before]:
        del os.environ[key]
    for key, val in before.items():
        if os.environ.get(key) != val:
            os.environ[key] = val


@pytest.fixture(autouse=True)
def _isolate_user_config(tmp_path_factory, monkeypatch):
    """把用户级配置(~/.loom 默认后端/默认 key)指向临时目录,防开发机的真 ~/.loom 泄漏进测试。"""
    monkeypatch.setenv("LOOM_HOME", str(tmp_path_factory.mktemp("loom_home")))


@pytest.fixture(autouse=True)
def _isolate_library_root(tmp_path_factory, monkeypatch):
    """把「知识库根」指向临时目录。

    2026-10-27 起文风档案住在 `<知识库>/语料库/`（作者裁定汇总到知识库，不再跟书走）⇒
    测试如果不改这一格，就会往开发机真实的 `E:\\Book\\知识库` 里写档案。
    知识库是作者的书稿数据，测试绝不能碰。
    """
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path_factory.mktemp("library")))


@pytest.fixture(autouse=True)
def _reset_turn_context():
    """每个用例收尾清空「本轮上下文」（`action_gate` 的 thread-local）。

    真机上不必清：一个请求线程只跑一轮。**测试进程里线程是复用的**——上一个用例跑过
    `run_turn`（于是设了 role/mode/via/started），下一个用例直接 `run_tool` 就会带着
    别人的轮上下文进门，被门槛莫名挡掉（0.9.0-beta P4 真踩过：`test_tishe_produces_proposal`
    被前一个用例的门槛挡红）。这是测试卫生，不是产品行为。
    """
    from loom import action_gate
    action_gate.reset()
    yield
    action_gate.reset()


@pytest.fixture
def quiet_mode(monkeypatch):
    """把行动模式钉成「安静」（门槛 1 = 恒放行）。

    用于「出卡流程本身」的用例：它们要验的是卡/落库/终结，不是门槛；门槛有三档和两个
    例外，各有专门用例（`test_p4_gate_words_and_trace` / `test_p4_wiring`）。
    不钉住的话，这些用例的结果会跟着**开发机 `~/.loom/prefs.json` 里作者选的档**变。
    """
    from loom import action_gate
    monkeypatch.setattr(action_gate, "_read_mode", lambda: action_gate.MODE_QUIET)


@pytest.fixture
def set_mode(monkeypatch):
    """把行动模式钉成指定档（`安静` / `默认` / `主动思考`），返回设置函数。

    通道层的 `run_turn` 会**自己**调 `begin_turn`（于是自己读一次模式），所以用例不能
    靠"先 begin_turn 再 run_turn"来摆模式——那会被覆盖。钉住模式**来源**才是对的。
    """
    from loom import action_gate

    def _set(mode: str) -> str:
        monkeypatch.setattr(action_gate, "_read_mode", lambda: mode)
        return mode

    return _set


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """离线铺一个真实项目骨架(含 agents / 外置大脑 / 中性默认指纹)。

    2026-11-10 第一章地基硬门：scaffold 默认 idea 为空，新硬门会把章 1 生成用例
    全拦下。这些用例测的是流水线/续跑/轨迹，不是地基门本身 ⇒ 夹具补一句话设定；
    缺项与纯空白行为由 tests/test_foundation_gate.py 专门构造。
    """
    root = scaffold_init("测试书", parent=tmp_path)
    from loom import navigator
    navigator.save_foundation(root, {"idea": "夹具默认一句话设定"})
    return root


class FakeBackend:
    """按 (system, user) -> str 的回调产出。on_chunk 给了就回放一次,够流式路径冒烟。"""

    def __init__(self, responder) -> None:
        self.responder = responder
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user: str, *, max_chars=None, on_chunk=None) -> str:
        self.calls.append((system, user))
        out = self.responder(system, user) if callable(self.responder) else self.responder
        if on_chunk and out:
            on_chunk(out)
        return out


def const(value: str):
    return lambda system, user: value


def _scripted_chunks(text: str, size: int = 6) -> list[str]:
    """把 text 切成 ~size 字的小块;额外在每个「用」紧跟「:/：」之间强制切一刀(哪怕落在
    整块内部)——保证流式测试总能驱动到「用」与「:」分两个 chunk 到达的边界场景
    (对话循环的行缓冲纪律必须在此场景下仍不漏协议行)。"""
    cuts = {i + 1 for i, ch in enumerate(text)
            if ch == "用" and i + 1 < len(text) and text[i + 1] in ":："}
    chunks: list[str] = []
    start, n = 0, len(text)
    while start < n:
        end = min(start + size, n)
        for cp in sorted(cuts):
            if start < cp < end:
                end = cp
                break
        chunks.append(text[start:end])
        start = end
    return chunks


class ScriptedBackend:
    """按顺序弹出预置回复(list pop)驱动多轮对话循环。`stream=True` 时把每条回复切成
    小块喂 on_chunk(见 `_scripted_chunks`,故意在「用」「:」之间切一刀),离线钉住
    §5.2 流式行缓冲纪律;`stream=False`(默认)时 on_chunk 给了就整段回放一次,与
    `FakeBackend` 同款「够流式路径冒烟」。回复列表耗尽后返回空串(不 IndexError)——
    对话循环「回喂再 complete」在脚本用完时能优雅终结,不炸测试。
    """

    def __init__(self, replies: list[str], *, stream: bool = False) -> None:
        self.replies = list(replies)
        self.stream = stream
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user: str, *, max_chars=None, on_chunk=None) -> str:
        self.calls.append((system, user))
        out = self.replies.pop(0) if self.replies else ""
        if on_chunk and out:
            if self.stream:
                for chunk in _scripted_chunks(out):
                    on_chunk(chunk)
            else:
                on_chunk(out)
        return out


def require_http_transport():
    """starlette TestClient 需要 httpx;openai 3.0 起环境里装的是 httpx2。

    两个都认——只写 importorskip("httpx") 的话,openai 3 环境下这批 endpoint 测试会
    【静默 skip】,覆盖率悄悄掉一块而 CI 依旧是绿的(比红更危险)。
    """
    import importlib
    for name in ("httpx", "httpx2"):
        try:
            importlib.import_module(name)
            return
        except ModuleNotFoundError:
            continue
    pytest.skip("需要 httpx 或 httpx2(starlette TestClient 的传输层依赖)")
