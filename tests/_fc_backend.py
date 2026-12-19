"""T-0 前置夹具（分派单 §4 / v3 §八）：可编程的 function-calling 流式假后端。

**为什么单独一个文件**：`conftest.py` 是核心运行与验收共用的写域，改它容易撞车；本文件是
验收与交付独占域里的新文件，测试直接 `from _fc_backend import FCStreamBackend`
（pytest 把 `loom-dev/src/tests` 插进 sys.path，所以裸模块名可用；`from tests._fc_backend import ...`
同样可用，因为 `loom-dev/src` 在 PYTHONPATH 上）。

**红线**：本夹具全程只在内存里跑，不 import openai、不发任何网络请求、不读不写 `~/.loom`
（见 `docs/task8-防再犯-测试不得触真实后端-20261115.md`）。它模拟的是「端点会怎么回」，
不是「真端点怎么回」。

六个可编程形状（对应 v3 §八 T-0 的四条要求 + P1b 的两条）：
  ① content + reasoning 分片（`delta.content` / `delta.reasoning_content`）
  ② tool_calls 分片，含 `index` 恒 0（本地端点实测行为，P0 探针第 4 项）
  ③ **完全没有** `tool_calls` 属性（非思考型 / 不给这个字段的供应商）——不是 None，是访问即 AttributeError
  ④ 流中途抛错（已分片照发，然后抛）
  ⑤ `stream=True` 在 `create()` 当场抛 400（端点不认流式）→ 第二次非流式可给同一形状
  ⑥ 记录 `complete_with_tools` 调用次数（T-21「提了卡就不再 re-complete」）

用法（核心运行可直接照抄）：

    from _fc_backend import FCStreamBackend, FCBackendError

    b = FCStreamBackend([
        {"deltas": [
            {"role": "assistant", "reasoning_content": "先想想"},
            {"content": "好，"},
            {"tool_calls": [{"index": 0, "id": "call_1", "name": "提卡", "arguments": '{"x":1}'}]},
        ], "finish_reason": "tool_calls",
           "usage": {"prompt_tokens": 11, "completion_tokens": 22, "total_tokens": 33}},
    ])
    res = b.complete_with_tools([], [], on_chunk=lambda s: None, on_reasoning=lambda s: None)
    assert res["reasoning"] == "先想想"
    assert b.fc_call_count == 1

要测「产品代码自己怎么聚合分片」，把它当假客户端注入真后端：

    real._client = b.client          # real.chat.completions.create(...) 会回放脚本
"""
from __future__ import annotations

from typing import Any, Iterable, Iterator


class FCBackendError(RuntimeError):
    """仿 openai SDK 的 APIError：带 `status_code` / `code`，让测试能断言回落分支认得出 400。"""

    def __init__(self, message: str, status_code: int = 400, code: str = "bad_request") -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code


class _Obj:
    """属性严格的对象：脚本里写了才有。没写的字段访问即 AttributeError。

    这是本夹具最关键的一条设计——真 SDK 里 `delta.tool_calls` 常常是 None（字段存在但为空），
    而有些供应商**根本没有这个属性**。两者对 `getattr(x, name, default)` 是同一件事，
    对 `x.tool_calls` 是两件事。用普通 dict 或 NamedTuple 就测不出这个区别。
    """

    def __init__(self, fields: dict[str, Any]) -> None:
        self.__dict__.update(fields)

    def __getattr__(self, name: str) -> Any:
        raise AttributeError(
            f"{type(self).__name__} 没有字段 {name!r}（脚本未提供 ⇒ 模拟该供应商不给这个字段）"
        )

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.__dict__})"


def _err(spec: Any) -> Exception:
    if isinstance(spec, Exception):
        return spec
    if isinstance(spec, dict):
        return FCBackendError(spec.get("message", "fake error"),
                              int(spec.get("status_code", 400)),
                              str(spec.get("code", "bad_request")))
    return FCBackendError(str(spec))


def _tool_call(item: dict, index_mode: str, bucket: int) -> _Obj:
    fields: dict[str, Any] = {}
    if index_mode != "absent":
        fields["index"] = 0 if index_mode == "zero" else bucket
    if "id" in item:
        fields["id"] = item["id"]
    if "name" in item or "arguments" in item:
        fields["function"] = _Obj({"name": item.get("name", ""), "arguments": item.get("arguments", "")})
    return _Obj(fields)


class _FakeCompletions:
    def __init__(self, backend: "FCStreamBackend") -> None:
        self._backend = backend

    def create(self, model: str = "", messages: list[dict] | None = None,
               tools: list[dict] | None = None, stream: bool = False, **kwargs: Any) -> Any:
        b = self._backend
        turn = b.script.pop(0) if b.script else {}
        b.create_calls.append({"model": model, "stream": stream, "tools": tools})
        if stream:
            boom = turn.get("raise_at_create")
            if boom is not None:
                raise _err(boom)
            return _ChunkStream(turn, b)
        # 非流式：同一形状（T-15 要求「同形状、不抛」）
        msg = dict(turn.get("message") or {})
        if not msg:
            for d in turn.get("deltas", []):
                for k in ("content", "reasoning_content", "tool_calls"):
                    if k in d:
                        msg[k] = d[k]
        return _Obj({"choices": [_Obj({"message": _Obj(msg), "finish_reason": turn.get("finish_reason", "")})],
                     "usage": _Obj(turn.get("usage") or {})})


class _ChunkStream:
    """可迭代的假流：逐帧吐 SDK 形状的 chunk；`raise_at_delta` 在指定帧之后抛。"""

    def __init__(self, turn: dict, backend: "FCStreamBackend") -> None:
        self.turn = turn
        self.backend = backend

    def __iter__(self) -> Iterator[_Obj]:
        turn, b = self.turn, self.backend
        bucket_of: dict[Any, int] = {}
        hit = 0
        for d in turn.get("deltas", []):
            tcs = d.get("tool_calls")
            frame: dict[str, Any] = {}
            for k, v in d.items():
                if k == "tool_calls":
                    continue
                frame[k] = v
            if tcs is not None:
                bucket = [bucket_of.setdefault(t.get("id"), len(bucket_of)) for t in tcs]
                frame["tool_calls"] = [_tool_call(t, b.index_mode, n) for t, n in zip(tcs, bucket)]
            chunk = {"choices": [_Obj({"delta": _Obj(frame),
                                       "finish_reason": d.get("finish_reason", "")})]}
            if "usage" in d:
                chunk["usage"] = _Obj(d["usage"])
            yield _Obj(chunk)
            hit += 1
            if turn.get("raise_at_delta") is not None and hit == int(turn["raise_at_delta"]):
                raise _err(turn["raise_at_delta_error"] if "raise_at_delta_error" in turn
                           else turn["raise_at_delta"])
        if turn.get("finish_reason") and hit == 0:
            yield _Obj({"choices": [_Obj({"delta": _Obj({}), "finish_reason": turn["finish_reason"]})]})


class _FakeClient:
    """形状必须与 openai SDK 的真 client 一致：`client.chat.completions.create(...)`。

    2026-11-17 修（需求方冒烟时抓到）：原来写成 `self.chat = _FakeCompletions(...)`，
    于是 `client.chat.completions` 不存在 —— 夹具自己的 `complete_with_tools` 一调就
    `AttributeError: '_FakeCompletions' object has no attribute 'completions'`；
    而且文档承诺的 `real._client = b.client`（注入真后端）同样会炸。
    包一层 `_Obj` 后两个用法都成立（真后端正是走 `_client.chat.completions.create`）。
    """

    def __init__(self, backend: "FCStreamBackend") -> None:
        self.chat = _Obj({"completions": _FakeCompletions(backend)})


class FCStreamBackend:
    """可编程 delta 序列：reasoning / content / tool_call 分片 / 中途抛错 /
    `stream=True` 抛 400 / 无 `tool_calls` 属性 / `index` 恒 0（本地端点实测行为）。"""

    def __init__(self, script: list[dict] | None = None, *,
                 stream: bool = True, throttle: int = 8,
                 index_mode: str = "zero",
                 text_replies: list[str] | None = None,
                 model: str = "fake-fc", provider: str = "fake") -> None:
        if index_mode not in ("zero", "natural", "absent"):
            raise ValueError("index_mode ∈ {zero, natural, absent}")
        self.script = list(script or [])
        self.stream = stream
        self.throttle = throttle
        self.index_mode = index_mode
        self.text_replies = list(text_replies or [])
        self.model = model
        self.provider = provider
        self.client = _FakeClient(self)
        # ⑥ 调用次数（T-21「提卡后不再 re-complete」靠这两个计数）
        self.fc_calls: list[dict] = []
        self.text_calls: list[dict] = []
        self.create_calls: list[dict] = []
        self.events: list[tuple[str, str]] = []      # ("chunk"/"reasoning", 实际回调收到的内容)
        self.last_usage: dict | None = None
        self.last_finish = ""
        self.last_partial: dict | None = None        # ④ 抛错前已聚合的内容

    # ---- Backend Protocol（文本路径，T-22 回落到这里）----
    def complete(self, system: str, user: str, *, max_chars: int | None = None,
                 on_chunk: Any = None, on_reasoning: Any = None,
                 agent_mode: bool = False, **kwargs: Any) -> str:
        self.text_calls.append({"system": system, "user": user})
        out = self.text_replies.pop(0) if self.text_replies else ""
        if on_chunk and out:
            on_chunk(out)
        return out

    # ---- FC 路径 ----
    def complete_with_tools(self, messages: list[dict], tools: list[dict], *,
                            max_chars: int | None = None,
                            on_chunk: Any = None, on_reasoning: Any = None,
                            stream: bool | None = None, **kwargs: Any) -> dict:
        stream = self.stream if stream is None else stream
        self.fc_calls.append({"messages": messages, "tools": tools, "stream": stream})
        resp = self.client.chat.completions.create(model=self.model, messages=messages,
                                                   tools=tools, stream=stream)
        self.last_partial = None
        if stream:
            return self._collect_stream(resp, on_chunk, on_reasoning)
        ch = resp.choices[0]
        msg = ch.message
        self.last_finish = getattr(ch, "finish_reason", "") or ""
        u = getattr(resp, "usage", None)
        if u is not None and getattr(u, "prompt_tokens", None) is not None:
            self.last_usage = {"prompt_tokens": getattr(u, "prompt_tokens", None),
                               "completion_tokens": getattr(u, "completion_tokens", None),
                               "total_tokens": getattr(u, "total_tokens", None)}
        calls = []
        for t in (getattr(msg, "tool_calls", None) or []):
            fn = getattr(t, "function", None)
            calls.append({"index": getattr(t, "index", None),
                          "id": getattr(t, "id", "") or "",
                          "name": getattr(fn, "name", "") or "",
                          "arguments": getattr(fn, "arguments", "") or ""})
        return {"content": (getattr(msg, "content", None) or "").strip(),
                "tool_calls": calls,
                "reasoning": getattr(msg, "reasoning_content", None) or ""}

    def _collect_stream(self, resp: Iterable[_Obj], on_chunk: Any, on_reasoning: Any) -> dict:
        cbuf, rbuf = "", ""
        buckets: dict[Any, dict] = {}
        order: list[Any] = []

        def flush(which: str) -> None:
            cb = on_chunk if which == "chunk" else on_reasoning
            buf = cbuf if which == "chunk" else rbuf
            if cb is not None and buf:
                self.events.append((which, buf))
                cb(buf)

        for chunk in resp:
            if getattr(chunk, "usage", None) is not None:
                u = chunk.usage
                self.last_usage = {"prompt_tokens": getattr(u, "prompt_tokens", None),
                                   "completion_tokens": getattr(u, "completion_tokens", None),
                                   "total_tokens": getattr(u, "total_tokens", None)}
            ch = chunk.choices[0]
            if getattr(ch, "finish_reason", None):
                self.last_finish = ch.finish_reason
            d = ch.delta
            piece = getattr(d, "content", None)
            if piece:
                cbuf += piece
                if len(cbuf) >= self.throttle:
                    flush("chunk")
                    cbuf = ""
            rp = getattr(d, "reasoning_content", None)
            if rp:
                rbuf += rp
                if len(rbuf) >= self.throttle:
                    flush("reasoning")
                    rbuf = ""
            tcs = getattr(d, "tool_calls", None)
            for t in (tcs or []):
                key = getattr(t, "index", None)
                if key is None:
                    key = getattr(t, "id", None) or f"order:{len(order)}"
                if key not in buckets:
                    buckets[key] = {"index": key, "id": "", "name": "", "arguments": ""}
                    order.append(key)
                fn = getattr(t, "function", None)
                got = buckets[key]
                if getattr(t, "id", None):
                    got["id"] += t.id
                if fn is not None:
                    got["name"] += getattr(fn, "name", "") or ""
                    got["arguments"] += getattr(fn, "arguments", "") or ""
        flush("chunk")
        flush("reasoning")
        calls = [buckets[k] for k in order]
        self.last_partial = {"content": cbuf, "tool_calls": calls, "reasoning": rbuf}
        return {"content": cbuf.strip(), "tool_calls": calls, "reasoning": rbuf}

    # ④ 中途抛错时，抛之前把已聚合内容留在 last_partial（上面已做）；这里补一个便利计数
    @property
    def fc_call_count(self) -> int:
        return len(self.fc_calls)

    @property
    def text_call_count(self) -> int:
        return len(self.text_calls)


class TextOnlyBackend(FCStreamBackend):
    """T-16 / T-22 用：`hasattr(backend, "complete_with_tools")` 为假的后端（CLI / Demo 形状）。"""

    def __getattr__(self, name: str) -> Any:
        if name == "complete_with_tools":
            raise AttributeError("该后端没有 complete_with_tools（模拟 Demo / CLI 后端）")
        raise AttributeError(name)


def script(turns: list[dict]) -> list[dict]:
    """便利函数：直接把 turns 当脚本（保持与 `FCStreamBackend([...])` 等价，方便读）。"""
    return list(turns)
