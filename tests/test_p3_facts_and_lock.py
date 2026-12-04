# -*- coding: utf-8 -*-
"""P3（C 事实前置 + F 连点不撞锁）的离线验收。

不联网：事实条目直接写成一个 JSON 数组塞给 handler；锁用同线程重复获取来验超时行为。
"""
from __future__ import annotations

import json
import time

import pytest

from loom import partner_store, partner_tools, usecases


def test_schema_里事实是可选_其余必填():
    specs = partner_tools.registry_specs("领航员")
    schema = partner_tools.schema_of(specs)
    tshe = next(s for s in schema if s["function"]["name"] == "propose_setting")
    req = tshe["function"]["parameters"]["required"]
    props = set(tshe["function"]["parameters"]["properties"])
    assert "事实" in props, "事实 必须出现在 properties 里（否则模型看不见这个参数）"
    assert "事实" not in req, "事实 是可选参数，不能进 required"
    assert "落点" in req and "内容" in req


def test_四元组仍然全必填_兼容老调用方():
    out = partner_tools.schema_of([("读文件", ("路径",), "读一个文件", "read_file")])
    assert out[0]["function"]["parameters"]["required"] == ["路径"]


def test_locked_slot_不吞掉事实():
    specs = partner_tools.registry_specs("知识顾问", locked_slot="外置大脑/设定集/a.md#b")
    tshe = next(s for s in specs if s[0] == "提设定")
    assert tshe[1] == ("内容", "事实"), tshe[1]


def test_提设定handler解析事实并升为确认(project):
    raw = json.dumps([{"实体": "逆息", "属性": "代价", "取值": "折损三年寿元"}],
                     ensure_ascii=False)
    got = partner_tools._handle_tishe(
        project, "外置大脑/设定集/50-自定义/测试-事实.md", "逆息每用一次折损三年寿元", raw)
    assert got["slot"] and got["content"]
    facts = got.get("事实")
    assert isinstance(facts, list) and len(facts) == 1, facts
    assert facts[0].get("状态") == "确认", facts[0]
    assert "逆息" in str(facts[0].get("实体"))


def test_事实解析失败不废掉候选卡(project):
    got = partner_tools._handle_tishe(
        project, "外置大脑/设定集/50-自定义/测试-坏事实.md", "内容一句", "这不是 JSON")
    assert got["slot"] and got["content"]          # 卡照出
    assert got.get("事实") == []                    # 只是没有事实


def test_没有事实参数时卡里是空数组(project):
    got = partner_tools._handle_tishe(
        project, "外置大脑/设定集/50-自定义/测试-无事实.md", "内容一句")
    assert got.get("事实") == []


def test_旧卡无事实键_confirm留痕跳过(project):
    """旧卡（无 `事实` 键）⇒ confirm 事件写「跳过(旧卡无抽取)」，**不许**当"没冲突"。"""
    pid = "p-test-old-card"
    partner_store.append_event(project, {
        "t": "proposal", "id": pid, "ts": "t-old",
        "slot": "外置大脑/设定集/50-自定义/旧卡.md", "content": "旧卡内容",
        "before": "", "new": {"kind": "file", "rel": "外置大脑/设定集/50-自定义/旧卡.md"},
    })
    out = usecases.partner_confirm(project, pid, ts="t-confirm")
    assert "error" not in out, out
    evs = [e for e in partner_store.read_events(project) if e.get("t") == "confirm"]
    assert evs, "没落 confirm 事件"
    assert evs[-1].get("事实比对") == "跳过(旧卡无抽取)", evs[-1]
    assert "事实冲突" not in evs[-1]


def test_锁默认仍是非阻塞(tmp_path):
    a = usecases.try_lock(tmp_path)
    assert a is not None
    try:
        assert usecases.try_lock(tmp_path) is None, "默认必须是老的非阻塞行为"
    finally:
        a.release()


def test_锁超时会等一会儿再失败(tmp_path):
    a = usecases.try_lock(tmp_path)
    assert a is not None
    try:
        t0 = time.time()
        got = usecases.try_lock(tmp_path, timeout=0.3)
        dt = time.time() - t0
        assert got is None
        assert dt >= 0.25, f"给了超时就没立刻返回，等得太短: {dt:.2f}s"
        assert dt < 3.0
    finally:
        a.release()


def test_锁超时后能正常拿到(tmp_path):
    a = usecases.try_lock(tmp_path)
    a.release()
    b = usecases.try_lock(tmp_path, timeout=1.0)
    assert b is not None
    b.release()


def test_write_lock透传超时(tmp_path):
    a = usecases.try_lock(tmp_path)
    try:
        with pytest.raises(usecases.ProjectBusyError):
            with usecases.write_lock(tmp_path, timeout=0.1):
                pass
    finally:
        a.release()
