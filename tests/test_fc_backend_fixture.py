# -*- coding: utf-8 -*-
"""T-0 夹具自检（`tests/_fc_backend.py`）。

**为什么要有这一条**：夹具本身也是代码，它坏了会让所有依赖它的测试"看起来红在产品上"。
2026-11-17 就发生过一次：`_FakeClient.chat` 直接给了 `_FakeCompletions`，于是
`client.chat.completions` 不存在，夹具自己的 `complete_with_tools` 第一次调用就
`AttributeError: '_FakeCompletions' object has no attribute 'completions'` —— 而那批交付单写的是"自测通过"。
这条测试把它钉住：夹具的 client 必须与 openai SDK 同形（`client.chat.completions.create`），
既能自用、也能直接注入真后端（`real._client = fake.client`）。
"""
import pytest

from _fc_backend import FCStreamBackend
from loom import backends as _backends


@pytest.fixture(autouse=True)
def _fake_key(monkeypatch):
    """构造真后端只需要**有**这个 key 的形状，本文件不发任何请求（夹具不联网）。"""
    monkeypatch.setenv("LOOM_OPENAI_COMPAT_KEY", "test-key-not-real")


class _Cfg:
    model = "fake-model"
    base_url = "http://127.0.0.1:1/v1"
    context_len = 32768


def _turn(*deltas, finish="tool_calls", usage=None):
    return {"deltas": list(deltas), "finish_reason": finish,
            "usage": usage or {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}}


def _real(script, index_mode="zero"):
    fake = FCStreamBackend(script, index_mode=index_mode)
    be = _backends.OpenAICompatBackend(_Cfg(), "openai_compat")
    be._client = fake.client          # 夹具文档承诺的用法，正是这里要验的
    return be, fake


def test_夹具自己能用_三键与计数():
    b = FCStreamBackend([_turn(
        {"reasoning_content": "先想想"},
        {"content": "好，"},
        {"tool_calls": [{"index": 0, "id": "call_1", "name": "提设定", "arguments": '{"内容":"x"}'}]},
    )])
    res = b.complete_with_tools([], [], on_chunk=lambda s: None, on_reasoning=lambda s: None)
    assert set(res.keys()) == {"content", "tool_calls", "reasoning"}
    assert res["reasoning"] == "先想想"
    assert len(res["tool_calls"]) == 1 and res["tool_calls"][0]["name"] == "提设定"
    assert b.fc_call_count == 1


def test_夹具的client与SDK同形_可注入真后端():
    """`client.chat.completions.create(...)` 必须存在；否则真后端一调就 AttributeError。"""
    b = FCStreamBackend()
    assert hasattr(b.client, "chat")
    assert hasattr(b.client.chat, "completions")
    assert callable(b.client.chat.completions.create)


def test_真后端在三种index形状下都把两个调用分得清():
    """本地端点单调用 `index` 恒 0（P0 实测）；夹具的 natural 模式按 id 分桶，续帧要重复带 id。"""
    no_id = _turn(
        {"tool_calls": [{"index": 0, "id": "c1", "name": "read_file", "arguments": '{"路径":'}]},
        {"tool_calls": [{"index": 0, "arguments": ' "a.md"}'}]},
        {"tool_calls": [{"index": 0, "id": "c2", "name": "提设定", "arguments": '{"内容":"x"}'}]},
    )
    with_id = _turn(
        {"tool_calls": [{"index": 0, "id": "c1", "name": "read_file", "arguments": '{"路径":'}]},
        {"tool_calls": [{"index": 0, "id": "c1", "arguments": ' "a.md"}'}]},
        {"tool_calls": [{"index": 0, "id": "c2", "name": "提设定", "arguments": '{"内容":"x"}'}]},
    )
    for mode, script in (("zero", no_id), ("natural", with_id), ("absent", no_id)):
        be, _fake = _real([script], index_mode=mode)
        r = be.complete_with_tools([], [], on_chunk=lambda s: None)
        assert len(r["tool_calls"]) == 2, (mode, r["tool_calls"])
        assert r["tool_calls"][0]["arguments"] == '{"路径": "a.md"}', (mode, r["tool_calls"])
        assert r["tool_calls"][1]["name"] == "提设定", (mode, r["tool_calls"])


def test_流式当场抛错时真后端回落且不抛():
    class _Boom(FCStreamBackend):
        pass

    fake = _Boom([], stream=True)
    # 让 create(stream=True) 当场抛：夹具用 turn 里的 boom / 或 stream=False + raise 约定
    fake.script = [{"deltas": [], "raise_at_delta": 1, "raise_at_delta_error": 400,
                    "boom": 400, "finish_reason": "stop"}]
    be = _backends.OpenAICompatBackend(_Cfg(), "openai_compat")
    be._client = fake.client
    r = be.complete_with_tools([], [], on_chunk=lambda s: None)
    assert isinstance(r, dict) and set(r.keys()) == {"content", "tool_calls", "reasoning"}
