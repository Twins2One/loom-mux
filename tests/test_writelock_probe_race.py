# -*- coding: utf-8 -*-
"""锁目录探测的防回归:两个写者**必须落在同一个锁目录**。

背景(2026-12-10,auditlog S3 并发验收时定位的既有 bug):
`writelock._lock_base()` 原来用固定文件名 `.probe` 测「这目录能不能写」——
拆开是 `write` + `unlink` 两步。两个进程同时启动时,A 写完删掉,B 的 `unlink` 撞上
`FileNotFoundError`,被 `except OSError: continue` 当成「这目录不可写」,于是 B 退到
系统临时目录。**结果:两个写者用两把不同的锁,跨进程互斥直接失效**——而且不报错、
不告警,只是悄悄不互斥。实测:8 个进程同时启动,10 轮里 4 轮分家;4 个进程 12 轮里 4 轮。

修法:探针按进程唯一(`.probe.<pid>`),且**删不掉不算不可写**(那说明别人顺手清过)。
这两条各配一条测试:第一条是确定性的白盒钉子,第二条是真起进程的黑盒佐证。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from loom import writelock

SRC = Path(__file__).resolve().parents[1]

_CHILD = (
    'import os, sys; os.environ["LOOM_HOME"] = sys.argv[1]; '
    'from loom.writelock import _lock_base; print(str(_lock_base()))'
)


# ── ① 确定性钉子:探针被别的进程删掉 ≠ 目录不可写 ─────────────────────────
def test_探针被别的进程删掉不算目录不可写(tmp_path, monkeypatch):
    """旧实现里 unlink 的 FileNotFoundError 与「写不进去」走同一个 `continue`,
    于是「别人抢先删了我的探针」被误判成「这盘写不了」⇒ 落到临时目录 ⇒ 锁分家。
    这里让 unlink 必然抛 FileNotFoundError(等价于并发撞车),断言仍选中 <LOOM_HOME>/locks。"""
    monkeypatch.setenv("LOOM_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(writelock, "_BASE_CACHE", [])
    real_unlink = Path.unlink

    def flaky_unlink(self, *args, **kwargs):
        if self.name.startswith(".probe"):
            raise FileNotFoundError(2, "另一进程抢先删掉了同名探针")
        return real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", flaky_unlink)
    base = writelock._lock_base()
    assert base == tmp_path / "home" / "locks", (
        f"捡到了 {base}：探针被并发清掉时退到了备用目录 —— 两个写者会用不同的锁")


def test_探针名字按进程唯一(tmp_path, monkeypatch):
    """同名探针是上面那个 bug 的根:名字里必须带 pid,才不会被别人删。"""
    monkeypatch.setenv("LOOM_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(writelock, "_BASE_CACHE", [])
    seen: list[str] = []
    real_write = Path.write_bytes

    def spy_write(self, data):
        seen.append(self.name)
        return real_write(self, data)

    monkeypatch.setattr(Path, "write_bytes", spy_write)
    writelock._lock_base()
    probes = [n for n in seen if n.startswith(".probe")]
    assert probes, "没看见探针写入"
    assert all(n == f".probe.{os.getpid()}" for n in probes), f"探针名字没带进程号:{probes}"


# ── ② 黑盒佐证:真起进程,看它们是不是用同一个锁目录 ───────────────────────
def test_同时启动的子进程必须落进同一个锁目录(tmp_path):
    """竞态是概率性的 ⇒ 跑三轮、每轮 8 个进程。旧实现每轮约 4 成会分家。"""
    env = dict(os.environ, PYTHONUTF8="1", PYTHONPATH=str(SRC))
    for rnd in range(3):
        home = tmp_path / f"home{rnd}"
        procs = [subprocess.Popen([sys.executable, "-X", "utf8", "-c", _CHILD, str(home)],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True, encoding="utf-8", env=env)
                 for _ in range(8)]
        outs: set[str] = set()
        for p in procs:
            out, err = p.communicate(timeout=60)
            assert p.returncode == 0, f"子进程挂了:{err[-800:]}"
            outs.add(out.strip())
        assert len(outs) == 1, (
            f"第 {rnd + 1} 轮子进程用了 {len(outs)} 个不同的锁目录 —— 跨进程互斥失效:{sorted(outs)}")
        assert outs == {str(home / "locks")}, f"没用上 <LOOM_HOME>/locks,而是 {outs}"
