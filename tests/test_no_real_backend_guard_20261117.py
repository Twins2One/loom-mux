# -*- coding: utf-8 -*-
"""守卫（验收与交付，2026-11-17）：测试不得触真实后端，也不得把假后端漏给别的测试。

背景（本次定位到的两类测试侧缺陷，不改产品源码）：
① 接缝错：`/api/agent/chat` 的 worker 走 `loom.routes.get_backend_for(cfg, "对话")`
   （loom/api/agents.py:349），不是 `loom.api.agents.get_backend`。只打后者会被绕过。
② 漏桩：`test_t1_review_single_step.py` 原来用直接赋值 `routes.get_backend_for = fake`
   （永不还原）⇒ 全量里后面的测试被它带绿；单跑红。
③ 漏 key：`loom.config.load_config` 两次 `load_dotenv(override=True)`（config.py:159-160）
   ⇒ 任何测试读到 key 都会写进**进程** os.environ，测试结束不还原。
   `test_night7_interleave` 全量偏绿就是靠这条漏 key（审查抓到一条真 401）。

这三条都是"测试侧"问题，本文件只读扫源码 + 跑一条无网络的判定，不改 `loom/**`。
"""
from __future__ import annotations

import os
import pathlib
import re

import pytest

TESTS_DIR = pathlib.Path(__file__).resolve().parent
SRC_DIR = TESTS_DIR.parent  # loom-dev/src


def _test_sources():
    return sorted(TESTS_DIR.rglob("*.py"))


def _code_lines(p: pathlib.Path):
    """扫代码行：先去掉三引号串（本文件自己的说明里写了被禁的写法，不能把它算成 offender）。"""
    text = p.read_text(encoding="utf-8")
    text = re.sub(r'(?s)""".*?"""', '""', text)
    text = re.sub(r"(?s)'''.*?'''", "''", text)
    return text.splitlines()


def test_测试不得用直接赋值改后端接缝_必须走monkeypatch():
    """直接赋值 = 永久漏桩（test_t1_review_single_step 原来的写法）。"""
    offenders = []
    for p in _test_sources():
        for n, line in enumerate(_code_lines(p), 1):
            s = line.strip()
            if not s or s.startswith("#") or "monkeypatch" in s:
                continue
            if re.search(r"(routes|server)\.(get_backend_for|get_backend)\s*=", s):
                offenders.append(f"{p.relative_to(SRC_DIR)}:{n}: {s}")
    assert not offenders, "测试里存在不还原的后端接缝直接赋值:\n" + "\n".join(offenders)


def test_测试不得把真key漏进进程环境():
    """本文件跑到的这一刻，进程里不该有 key；若前面某条测试漏了，这条会红并点名文件。"""
    if os.environ.get("DEEPSEEK_API_KEY"):
        writers = [f"{p.relative_to(SRC_DIR)}" for p in _test_sources()
                   if "DEEPSEEK_API_KEY=" in p.read_text(encoding="utf-8")]
        pytest.fail(f"进程环境里有真 key；写它的测试文件（load_dotenv override=True 会漏）: {writers}")


def test_对话端点取后端的接缝必须是routes_get_backend_for():
    """钉住接缝：接缝一旦被挪走，所有只打 get_backend 的测试会静默改走真后端。"""
    src = (SRC_DIR / "loom" / "api" / "agents.py").read_text(encoding="utf-8")
    m = re.search(r"def agent_chat_ep.*?(?=\n@router)", src, re.S)
    assert m, "找不到 /api/agent/chat 的端点函数"
    assert "get_backend_for(cfg, \"对话\")" in m.group(0), \
        "对话端点不再走 routes.get_backend_for ⇒ 测试桩点需重新核对"


def test_没key时取后端会抛_不会发出网络请求(tmp_path, monkeypatch):
    """这条是"红得看得见"的判定：无 key ⇒ 当场抛，不会连网络。"""
    from loom import routes
    from loom.config import load_config

    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    (tmp_path / "loom.toml").write_text('[book]\ntitle="guard"\n', encoding="utf-8")
    cfg = load_config(tmp_path)
    try:
        routes.get_backend_for(cfg, "对话")
    except Exception as e:
        assert "key" in str(e).lower() or type(e).__name__ == "LoomBackendError", str(e)
        return
    pytest.fail("没 key 却拿到了后端 ⇒ 这条链会真的去连外部端点")
