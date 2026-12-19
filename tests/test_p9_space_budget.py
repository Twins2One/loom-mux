# -*- coding: utf-8 -*-
"""P9 / F4：占用页的扫描预算（2026-12-11）。

事故形状：`GET /api/space` 前端 20 s 超时、面板空白。定因后确认**不是端点坏**，是
「日志」那一项在 `LOOM_HOME` 上**无界递归**（实测 131.5 s / 41.6 s），把整页拖死。

三条要固化的性质：
1. **超预算只截断，不抛异常**，并且把「被截断」明确交给调用方（别静默给偏小的数字）；
2. **截断只会少报，不会多报** —— `可清` 只在真数到媒体件时才为真，`clean()` 的行为不因截断而变；
3. **「日志」只认 Loom 自己写日志的固定落点**，不再递归整个数据目录。

夹具一律 ≤500 文件、全在 `tmp_path` 里（不碰任何真实目录）。
"""
from __future__ import annotations

import time
import types
from pathlib import Path

import pytest

from loom import space


# ── 工具 ───────────────────────────────────────────────────────────────────
def _tree(root: Path, *, dirs: int, per_dir: int, suffix: str = ".bin", size: int = 10) -> int:
    """造一棵 dirs 个子目录、每个 per_dir 个文件的小树，返回条目总数。"""
    n = 0
    for d in range(dirs):
        sub = root / f"d{d}"
        sub.mkdir(parents=True, exist_ok=True)
        for f in range(per_dir):
            (sub / f"f{f}{suffix}").write_bytes(b"x" * size)
            n += 1
    return n


def _fake_clock(monkeypatch, step: float = 10.0):
    """把 `space.time` 换成一个「每读一次就跳 10 秒」的假时钟。

    只替换 `space` 这个模块名空间里的 `time`，不动全局 `time` —— 于是任何 `_walk`
    在第一轮就会超预算，截断是可复现的，不靠"机器慢不慢"。
    """
    t = {"now": 1000.0}

    def monotonic() -> float:
        t["now"] += step
        return t["now"]

    monkeypatch.setattr(space, "time", types.SimpleNamespace(
        monotonic=monotonic, time=time.time,
        strftime=time.strftime, localtime=time.localtime))


@pytest.fixture(autouse=True)
def _isolate(tmp_path, monkeypatch):
    """把知识库指到临时目录：`summary()` 会扫它，别碰开发机上真的知识库。"""
    monkeypatch.setenv("LOOM_LIBRARY_ROOT", str(tmp_path / "lib"))
    monkeypatch.setenv("LOOM_HOME", str(tmp_path / "loom_home"))


# ── ① 截断：不抛异常、结构完整、状态说得清 ─────────────────────────────────
def test_超预算只截断不抛异常(tmp_path, monkeypatch):
    root = tmp_path / "many"
    _tree(root, dirs=10, per_dir=20)          # 200 个文件，全在子目录里
    _fake_clock(monkeypatch)

    stats: dict = {}
    out = space._walk(root, deadline_ms=50, stats=stats)   # 不 raise 就是这条的判据

    assert isinstance(out, tuple) and len(out) == 3
    total, count, newest = out
    assert stats["被截断"] is True
    assert stats["已扫条目数"] >= 0 and isinstance(stats["已扫文件数"], int)
    assert total == 0 and count == 0, "一轮没扫完就停：数字必须是下限，不能凭空编"
    assert newest == 0.0


def test_正常小目录不会被误截断(tmp_path):
    root = tmp_path / "small"
    n = _tree(root, dirs=5, per_dir=20)       # 100 个文件
    stats: dict = {}
    total, count, newest = space._walk(root, stats=stats)   # 走默认 1500 ms 预算

    assert stats["被截断"] is False, "小目录不该被截断"
    assert count == n and total == n * 10
    assert newest > 0


def test_截断后summary必须说出来(tmp_path, monkeypatch):
    """F4 的 P0 不是"慢"，是**慢得没声音**：给一个偏小的数，没人知道它偏小。"""
    root = tmp_path / "cache"
    (root / "p").mkdir(parents=True)
    (root / "p" / "video.mp4").write_bytes(b"x" * 100)
    from loom.study import video
    monkeypatch.setattr(video, "cache_dir", lambda: root)

    monkeypatch.setattr(space, "_log_usage",
                        lambda u, deadline_ms=None: (1, 1, 0.0, True, 9, str(u)))
    out = space.summary()

    assert out["截断项"] == ["日志"], out["截断项"]
    assert out["截断项数"] == 1
    assert "下限" in out["截断说明"] and "日志" in out["截断说明"]
    log = next(i for i in out["项"] if i["key"] == "日志")
    assert log["扫描截断"] is True and log["已扫文件数"] == 9


def test_没有截断时截断项为空(tmp_path):
    out = space.summary()
    assert out["截断项"] == [] and out["截断项数"] == 0
    assert out["截断说明"] == ""


# ── ② 截断只会少报，不会多报 ───────────────────────────────────────────────
def test_截断时可清只会变假不会变真(tmp_path, monkeypatch):
    from loom.study import video
    cache = tmp_path / "cache"
    (cache / "p").mkdir(parents=True)
    (cache / "p" / "video.mp4").write_bytes(b"x" * 100)
    monkeypatch.setattr(video, "cache_dir", lambda: cache)

    before = next(i for i in space.summary()["项"] if i["key"] == "取稿缓存")
    assert before["可清"] is True, before      # 不截断：真数到了媒体件

    _fake_clock(monkeypatch)
    after = next(i for i in space.summary()["项"] if i["key"] == "取稿缓存")
    assert after["可清"] is False, f"截断只该少报：{after}"
    assert after["扫描截断"] is True
    # 仍然只剩下限：数字没有被编大
    assert after["大小"] == 0 and after["文件数"] == 0


def test_截断不影响clean真删(tmp_path, monkeypatch):
    """`clean()` 的复算是**不限时**的（刻意），所以统计截断不会让它少删或错删。"""
    from loom.study import video
    cache = tmp_path / "cache"
    work = cache / "v2" / "BV1" / "p1"
    (work / "frames").mkdir(parents=True)
    (work / "video.mp4").write_bytes(b"x" * 1000)
    (work / "audio.m4a").write_bytes(b"x" * 500)
    (work / "frames" / "f1.jpg").write_bytes(b"x" * 100)
    (work / "asr.json").write_text("[]", encoding="utf-8")
    monkeypatch.setattr(video, "cache_dir", lambda: cache)

    _fake_clock(monkeypatch)                   # 统计侧全面截断
    out = space.clean("取稿缓存")
    assert out["ok"] is True, out
    assert out["清掉文件数"] == 3 and out["清掉字节"] == 1600
    assert out["剩字节"] == len("[]"), f"复算被预算影响到了：{out}"
    assert not (work / "frames" / "f1.jpg").exists(), "帧图没删掉"
    assert (work / "asr.json").exists(), "json 被误删了"


# ── ③ 「日志」只认固定落点，不再递归整个 LOOM_HOME ─────────────────────────
def test_日志只扫顶层与logs子目录(tmp_path, monkeypatch):
    home = tmp_path / "loom_home"
    (home / "vendor" / "big").mkdir(parents=True)
    (home / "vendor" / "big" / "model.log").write_bytes(b"x" * 5000)   # 深层：不该算
    (home / "其他" / "deep").mkdir(parents=True)
    (home / "其他" / "deep" / "x.log").write_bytes(b"x" * 700)         # 深层：不该算
    (home / "app.log").write_bytes(b"y" * 100)                          # 顶层：算
    (home / "loom-window.log").write_bytes(b"y" * 50)                   # 顶层：算
    (home / "logs").mkdir()
    (home / "logs" / "run.log").write_bytes(b"z" * 30)                  # logs/：算
    monkeypatch.setenv("LOOM_HOME", str(home))

    item = next(i for i in space.summary()["项"] if i["key"] == "日志")
    assert item["大小"] == 100 + 50 + 30, item
    assert item["文件数"] == 3, item
    assert item["扫描截断"] is False
    assert "vendor" not in str(item["路径"])


def test_日志项在深层大目录下仍然很快(tmp_path, monkeypatch):
    """验收口径：LOOM_HOME 指到大目录时，这一项 < 1 s（原来 131.5 s）。"""
    home = tmp_path / "loom_home"
    home.mkdir()
    (home / "app.log").write_bytes(b"y" * 100)
    _tree(home / "deep", dirs=20, per_dir=20, suffix=".log", size=50)   # 400 个深层 .log
    monkeypatch.setenv("LOOM_HOME", str(home))

    t0 = time.monotonic()
    size, count, _newest, truncated, _scanned, _paths = space._log_usage(home)
    elapsed = time.monotonic() - t0

    assert (size, count, truncated) == (100, 1, False), f"深层 .log 被扫了：{size}/{count}"
    assert elapsed < 1.0, f"日志项耗时 {elapsed:.3f}s，超过 1 s 验收线"


def test_日志项不存在时不报错(tmp_path, monkeypatch):
    monkeypatch.setenv("LOOM_HOME", str(tmp_path / "什么都没有"))
    item = next(i for i in space.summary()["项"] if i["key"] == "日志")
    assert item["文件数"] == 0 and item["大小"] == 0 and item["可清"] is False


# ── ④ 面板整体：总预算也能兜住 ─────────────────────────────────────────────
def test_整页总预算把后面的项也按截断交代(tmp_path, monkeypatch):
    _fake_clock(monkeypatch)              # 假时钟：每次读数跳 10 s ⇒ 有内容的项必然截断
    items = space.categories(total_budget_ms=1)
    assert items, "总预算再紧，结构也要完整"
    assert all("扫描截断" in i for i in items)
    assert any(i["扫描截断"] for i in items), "预算用尽时后面那些项必须标成截断"
    assert all(isinstance(i["可清"], bool) for i in items)
