# -*- coding: utf-8 -*-
"""0.9.1 ① 的 S1–S5 验收:审查图景事件日志(append-only + 线性 hash 链)。

验的是交接件 §4.2 的五条标准里属于 S1–S5 的那四条:
    崩溃后能从事件重放 / 篡改任一行能被检出 / 多进程并发不产生坏行 / 坏行隔离不删原文。
(200k 压测是 S9,不在这里。)

**并发那条必须真起子进程**:同进程开线程只能验到 threading.Lock 那一层,
OS 文件锁(msvcrt / flock)是不是真的跨进程挡得住,只有子进程能回答。
所有用例只用 `tmp_path`,绝不碰任何真实书。
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from loom import auditlog as A, paths
from loom.writelock import FileLock, lock_path

SRC = Path(__file__).resolve().parents[1]


# ── 小工具 ─────────────────────────────────────────────────────────────────
def _events_file(root: Path) -> Path:
    return A.events_path(root)


def _lines(root: Path) -> list[bytes]:
    return _events_file(root).read_bytes().split(b"\n")[:-1]


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def _prefix_untouched(before: bytes, after: bytes) -> None:
    """坏行隔离的硬口径:动完之后,**原有字节**的 sha256 必须一字不差。"""
    assert after.startswith(before), "追加之后原文不再是前缀 —— 有字节被改了"
    assert _sha(after[:len(before)]) == _sha(before), "原有字节的 sha256 变了"


def _child(code: str, *args, expect: int | None = 0):
    """跑一个真子进程。PYTHONPATH 指到 src,别指望调用者的 cwd 一定对。

    `expect=None` ⇒ 不检查退出码(崩溃用例用:孩子故意 os._exit(9))。
    """
    env = dict(os.environ, PYTHONUTF8="1", PYTHONPATH=str(SRC))
    r = subprocess.run([sys.executable, "-X", "utf8", "-c", code, *map(str, args)],
                       capture_output=True, text=True, encoding="utf-8",
                       env=env, timeout=60)
    if expect is not None:
        assert r.returncode == expect, f"子进程挂了({r.returncode}):\n{r.stderr[-2000:]}"
    return r


def _popen(code: str, *args):
    env = dict(os.environ, PYTHONUTF8="1", PYTHONPATH=str(SRC))
    return subprocess.Popen([sys.executable, "-X", "utf8", "-c", code, *map(str, args)],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, encoding="utf-8", env=env)


# ── S1:目录 + 空日志 + 最小 append(含 fsync)────────────────────────────────
def test_第一次追加就是创世记录(tmp_path):
    rec = A.append_event(tmp_path, "chapter_review", {"ch": 1, "verdict": "过"})
    assert rec["event_seq"] == 1
    assert rec["prev_hash"] == "0" * 64, "创世记录的前驱必须是 64 个 0"
    assert len(rec["event_hash"]) == 64
    assert rec["created_at"].endswith("Z")
    assert rec["payload"] == {"ch": 1, "verdict": "过"}
    assert rec["actor"] == "agent"
    p = _events_file(tmp_path)
    assert p.is_file() and p.parent.name == "审查图景"
    assert json.loads(p.read_text(encoding="utf-8"))["event_seq"] == 1


def test_路径常量都在paths里且目录叫审查图景(tmp_path):
    assert paths.AUDIT_DIR == "审查图景"
    assert paths.EVENTS_REL == "审查图景/events.jsonl"
    assert paths.AUDIT_CHECKPOINTS_REL == "审查图景/checkpoints"
    assert paths.audit_events_path(tmp_path) == tmp_path / "审查图景" / "events.jsonl"
    assert paths.audit_checkpoints_dir(tmp_path) == tmp_path / "审查图景" / "checkpoints"


def test_每条事件只发一次write且立刻fsync(tmp_path, monkeypatch):
    """半行只能来自「一次 write 没写完整」,所以必须是一次 os.write 写整行 + fsync。

    只统计**带事件行特征**的那几次 write:进程里别的代码(pytest 的 capture 等)也会走
    os.write,不该被算进来。"""
    writes: list[bytes] = []
    syncs: list[int] = []
    real_write, real_fsync = os.write, os.fsync

    def spy_write(fd, data):
        if b'"prev_hash"' in bytes(data):
            writes.append(bytes(data))
        return real_write(fd, data)

    def spy_fsync(fd):
        syncs.append(fd)
        return real_fsync(fd)

    monkeypatch.setattr(os, "write", spy_write)
    monkeypatch.setattr(os, "fsync", spy_fsync)
    A.append_event(tmp_path, "k", {"i": 1})
    monkeypatch.undo()
    assert len(writes) == 1, f"一次追加发了 {len(writes)} 次 write"
    assert writes[0].endswith(b"\n") and writes[0].count(b"\n") == 1
    assert syncs, "没 fsync —— 断电后这行会「消失但调用方以为写了」"
    assert _events_file(tmp_path).read_bytes() == writes[0]


def test_序列化不了的payload当场失败且不留半行(tmp_path):
    with pytest.raises(A.AuditEventError) as e:
        A.append_event(tmp_path, "k", {"obj": object()})
    assert e.value.code == "payload_unserializable"
    assert not _events_file(tmp_path).exists(), "失败也不该留下空文件"


def test_空kind直接拒绝(tmp_path):
    with pytest.raises(ValueError):
        A.append_event(tmp_path, "  ", {"i": 1})


# ── S2:hash 链 ─────────────────────────────────────────────────────────────
def test_链字段齐全且能自验(tmp_path):
    recs = [A.append_event(tmp_path, "k", {"i": i}) for i in range(3)]
    assert [r["event_seq"] for r in recs] == [1, 2, 3]
    for prev, cur in zip(recs, recs[1:]):
        assert cur["prev_hash"] == prev["event_hash"], "prev_hash 必须指向上一条的 event_hash"
    assert recs[0]["prev_hash"] == A.GENESIS_PREV
    v = A.verify_chain(tmp_path)
    assert v["ok"] is True and v["checked"] == 3 and v["first_bad_seq"] is None
    assert v["last_event_hash"] == recs[-1]["event_hash"]


def test_中间行改一个字节被检出(tmp_path):
    for i in range(4):
        A.append_event(tmp_path, "k", {"i": i})
    p = _events_file(tmp_path)
    lines = p.read_bytes().split(b"\n")
    b = bytearray(lines[1])
    at = b.find(b'"i":1') + 4          # payload 里的值:1 -> 7(JSON 仍然合法)
    assert b[at:at + 1] == b"1"
    b[at] = ord("7")
    lines[1] = bytes(b)
    p.write_bytes(b"\n".join(lines))

    v = A.verify_chain(tmp_path)
    assert v["ok"] is False
    assert v["first_bad_seq"] == 2, v
    assert v["first_bad_line"] == 2
    assert "hash" in v["reason"], v["reason"]
    assert v["checked"] == 1, "坏行之前那一条应当仍算验过"


def test_把prev_hash改掉也断链(tmp_path):
    """prev_hash 参与 hash 计算 ⇒ 光改它不用重算就露馅。"""
    for i in range(3):
        A.append_event(tmp_path, "k", {"i": i})
    p = _events_file(tmp_path)
    lines = p.read_bytes().split(b"\n")
    obj = json.loads(lines[2].decode("utf-8"))
    obj["prev_hash"] = "a" * 64
    lines[2] = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    p.write_bytes(b"\n".join(lines))
    v = A.verify_chain(tmp_path)
    assert v["ok"] is False and v["first_bad_line"] == 3


def test_自己重算hash也接不上链(tmp_path):
    """攻击者把某行改完顺手重算 event_hash:自证通过,但 prev_hash 对不上前一条 ⇒ 仍被抓。

    这条用例是「链内自洽 ≠ 整体可信」的最小演示。"""
    for i in range(3):
        A.append_event(tmp_path, "k", {"i": i})
    p = _events_file(tmp_path)
    lines = p.read_bytes().split(b"\n")
    obj = json.loads(lines[1].decode("utf-8"))
    obj["payload"]["i"] = 99
    obj["event_hash"] = A.event_hash_of(obj)      # 自证:对得上自己
    lines[1] = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    p.write_bytes(b"\n".join(lines))
    v = A.verify_chain(tmp_path)
    assert v["ok"] is False, "自证通过、链断了 —— 必须报出来"
    # 断点落在**下一条**:它记的 prev_hash 是改之前那一版的 hash,于是接不上。
    assert v["first_bad_line"] == 3, v
    assert v["first_bad_seq"] == 3, v
    assert v["reason"].endswith("[prev_hash_mismatch]"), v["reason"]


def test_空书校验是干净的(tmp_path):
    v = A.verify_chain(tmp_path)
    assert v["ok"] is True and v["checked"] == 0 and v["first_bad_seq"] is None


# ── S3:单 writer 锁(跨进程)────────────────────────────────────────────────
_BURST = r'''
import json, sys
from loom import auditlog as A
root, tag, n = sys.argv[1], sys.argv[2], int(sys.argv[3])
print(json.dumps([A.append_event(root, "burst", {"tag": tag, "i": i})["event_seq"]
                  for i in range(n)]))
'''


def test_多进程并发写不坏行(tmp_path):
    """真起 4 个子进程各写 30 条:行数 = N×M、seq 连续不重、无半行、链能整验。"""
    n_proc, per = 4, 30
    procs = [_popen(_BURST, tmp_path, f"p{i}", per) for i in range(n_proc)]
    seqs: list[int] = []
    for p in procs:
        out, err = p.communicate(timeout=120)
        assert p.returncode == 0, f"子进程挂了({p.returncode}):\n{err[-2000:]}"
        seqs.extend(json.loads(out))

    assert len(seqs) == n_proc * per, f"写进去 {len(seqs)} 条,应为 {n_proc * per}"
    assert sorted(seqs) == list(range(1, n_proc * per + 1)), "seq 有重复或跳号 —— 锁没挡住"

    blob = _events_file(tmp_path).read_bytes()
    assert blob.endswith(b"\n"), "文件尾是半行"
    lines = blob.split(b"\n")[:-1]
    assert len(lines) == n_proc * per, f"盘上 {len(lines)} 行,应为 {n_proc * per}"
    for i, ln in enumerate(lines, 1):
        obj = json.loads(ln.decode("utf-8"))
        assert obj["event_seq"] == i, f"第 {i} 行的 seq 是 {obj['event_seq']}"

    v = A.verify_chain(tmp_path)
    assert v["ok"] is True, v
    assert v["checked"] == n_proc * per


def test_同进程多线程也是连续seq(tmp_path):
    with ThreadPoolExecutor(max_workers=6) as ex:
        recs = list(ex.map(lambda i: A.append_event(tmp_path, "t", {"i": i}), range(60)))
    assert sorted(r["event_seq"] for r in recs) == list(range(1, 61))
    assert A.verify_chain(tmp_path)["ok"] is True


def test_拿不到写锁就失败而不是无保护追加(tmp_path, monkeypatch):
    """锁文件被别的进程占着时必须报错;绝不能「拿不到锁也照样写」。"""
    monkeypatch.setattr(A, "LOCK_WAIT_DEFAULT", 0.2)
    holder = FileLock(lock_path(tmp_path, A.LOCK_KIND))
    assert holder.acquire() is True
    try:
        with pytest.raises(A.AuditLockError):
            A.append_event(tmp_path, "k", {"i": 1})
    finally:
        holder.release()
    assert not _events_file(tmp_path).exists(), "被锁挡住却还是写了盘"
    assert A.append_event(tmp_path, "k", {"i": 1})["event_seq"] == 1


def test_审查追加不借写锁(tmp_path):
    """事件追加用独立锁名:织章持写锁几分钟时,审查事件不该被它卡住。"""
    assert lock_path(tmp_path, A.LOCK_KIND) != lock_path(tmp_path, "write")


# ── S4:坏行隔离 + RecoveryEvent(原文一字不动)──────────────────────────────
_JUNK = b'{"event_seq": 9, "prev_hash": '      # 半行(截断在字符串中间)


def test_半行尾巴不会被新事件粘上(tmp_path):
    """崩溃可能停在半行中间(没有收尾换行)。新记录必须另起一行,别粘在坏行屁股上。"""
    for i in range(2):
        A.append_event(tmp_path, "k", {"i": i})
    p = _events_file(tmp_path)
    with open(p, "ab") as f:
        f.write(_JUNK)
    before = p.read_bytes()

    A.append_event(tmp_path, "after", {"x": 1})
    after = p.read_bytes()
    _prefix_untouched(before, after)

    kinds = [e["kind"] for e in A.read_events(tmp_path)]
    assert kinds[:2] == ["k", "k"]
    assert "recovery" in kinds, f"半行没记账:{kinds}"
    rec = next(e for e in A.read_events(tmp_path) if e["kind"] == "recovery")
    assert rec["event_seq"] == 3, "recovery 应紧跟链尾(seq 3),而不是被坏行挤成 4"
    assert rec["payload"]["bad_line_no"] == 3
    assert rec["payload"]["reason"] == "bad_json"
    assert rec["payload"]["raw_sha256"] == hashlib.sha256(_JUNK).hexdigest()


def test_中间坏行由recover记账且原文不动(tmp_path):
    for i in range(4):
        A.append_event(tmp_path, "k", {"i": i})
    p = _events_file(tmp_path)
    lines = p.read_bytes().split(b"\n")
    lines.insert(2, b'{"half": ')                  # 第 3 行插一条坏行
    p.write_bytes(b"\n".join(lines))
    before = p.read_bytes()

    out = A.recover(tmp_path)
    after = p.read_bytes()
    # 结构坏行(base64/半行那种「读都读不出来」的)**不切断链**:跳过它,后面的 4、5 两条
    # 照样接在 2 后面 ⇒ 四条有效事件全部通过校验。这正是 B-1 要的:一条垃圾行不该把
    # 后面整段历史判死,否则告警会和真篡改分不开。
    assert out == {"checked": 4, "bad_lines": [3], "appended": 1, "unrecoverable": []}, out
    _prefix_untouched(before, after)
    assert b'{"half": ' in after, "坏行原文被删了"

    rec = next(e for e in A.read_events(tmp_path) if e["kind"] == "recovery")
    assert rec["payload"]["bad_line_no"] == 3
    assert rec["payload"]["raw_sha256"] == hashlib.sha256(b'{"half": ').hexdigest()
    assert rec["actor"] == "system"


def test_重复recover不重复记账(tmp_path):
    A.append_event(tmp_path, "k", {"i": 0})
    p = _events_file(tmp_path)
    p.write_bytes(p.read_bytes() + b"garbage\n")
    first = A.recover(tmp_path)
    snapshot = p.read_bytes()
    second = A.recover(tmp_path)
    assert first["appended"] == 1 and second["appended"] == 0, (first, second)
    assert p.read_bytes() == snapshot, "第二次 recover 动了文件"


def test_recovery事件不抄坏行原文(tmp_path):
    A.append_event(tmp_path, "k", {"i": 0})
    bad = '作者不该被抄进事件的内容-XYZ'.encode("utf-8")
    p = _events_file(tmp_path)
    p.write_bytes(p.read_bytes() + bad + b"\n")
    A.recover(tmp_path)
    line = _lines(tmp_path)[-1]
    assert bad not in line, "坏行原文被抄进事件了(半行/超长行会毁掉日志)"
    rec = json.loads(line.decode("utf-8"))
    assert sorted(rec["payload"]) == ["bad_line_no", "raw_sha256", "reason"]


def test_坏行之后的新事件仍接在链尾(tmp_path):
    for i in range(2):
        A.append_event(tmp_path, "k", {"i": i})
    p = _events_file(tmp_path)
    p.write_bytes(p.read_bytes() + b"broken line\n")
    rec = A.append_event(tmp_path, "after", {"x": 1})
    assert rec["event_seq"] == 4, "坏行不占 seq:2 条有效 + 1 条 recovery + 本条 = 4"
    v = A.verify_chain(tmp_path)
    assert v["last_seq"] == 4
    assert v["bad_lines"] == [3], "坏行仍然留着(隔离,不是修复)"


def test_read_events跳过坏行也不抛(tmp_path):
    A.append_event(tmp_path, "k", {"i": 0})
    p = _events_file(tmp_path)
    p.write_bytes(p.read_bytes() + b"not json\n")
    A.append_event(tmp_path, "k", {"i": 1})
    assert [e["payload"]["i"] for e in A.read_events(tmp_path) if e["kind"] == "k"] == [0, 1]


# ── S5:重放 ────────────────────────────────────────────────────────────────
def test_重放折出的状态与校验一致(tmp_path):
    for i in range(5):
        A.append_event(tmp_path, "finding" if i % 2 else "note", {"i": i},
                       actor="reviewer" if i < 2 else "agent")
    fold = A.replay(tmp_path)
    assert fold["events"] == 5 and fold["last_seq"] == 5
    assert fold["by_kind"] == {"finding": 2, "note": 3}, fold["by_kind"]
    assert fold["by_actor"] == {"agent": 3, "reviewer": 2}, fold["by_actor"]
    assert fold["latest_by_kind"]["finding"] == 4, fold["latest_by_kind"]   # i=3 那条
    assert fold["latest_by_kind"]["note"] == 5
    assert fold["bad_lines"] == []
    assert fold["last_event_hash"] == A.verify_chain(tmp_path)["last_event_hash"]


_CHILD_CRASH = r'''
import json, os, sys
from loom import auditlog as A
root, n, half = sys.argv[1], int(sys.argv[2]), sys.argv[3] == "1"
for i in range(n):
    A.append_event(root, "crash", {"i": i})
if half:
    with open(str(A.events_path(root)), "ab") as f:
        f.write(b'{\"event_seq\": 99, \"prev_')     # 模拟 write 写到一半进程被杀
os._exit(9)                                          # 硬退出:不走任何清理
'''


def test_崩溃后重放与写入时一致(tmp_path):
    r = _child(_CHILD_CRASH, tmp_path, 12, "0", expect=None)
    assert r.returncode == 9, "孩子该被硬杀(没有收尾)"
    fold = A.replay(tmp_path)
    assert fold["events"] == 12 and fold["last_seq"] == 12
    assert A.verify_chain(tmp_path)["ok"] is True
    assert A.verify_chain(tmp_path)["last_seq"] == 12, "崩溃后链尾仍是最后一条完整事件"


def test_崩溃停在半行时重放只算完整事件(tmp_path):
    r = _child(_CHILD_CRASH, tmp_path, 12, "1", expect=None)
    assert r.returncode == 9
    p = _events_file(tmp_path)
    before = p.read_bytes()
    assert not before.endswith(b"\n"), "场景没构造出来:孩子没留下半行"

    fold = A.replay(tmp_path)
    assert fold["events"] == 12, "半行不该被当成一条事件"
    assert fold["bad_lines"] == [13]
    v = A.verify_chain(tmp_path)
    assert v["ok"] is False and v["first_bad_line"] == 13 and v["first_bad_seq"] == 13

    out = A.recover(tmp_path)
    assert out["appended"] == 1
    _prefix_untouched(before, p.read_bytes())
    assert p.read_bytes().endswith(b"\n")


# ── 返工 A-1:非标准 JSON 必须在**进锁之前**挡掉 ────────────────────────────
def _no_constants(x):
    raise ValueError(f"payload 里出现了非标准 JSON 常量:{x}")


@pytest.mark.parametrize("payload,code", [
    ({"v": float("nan")}, "payload_non_finite"),
    ({"v": float("inf")}, "payload_non_finite"),
    ({"v": [1, {"deep": float("-inf")}]}, "payload_non_finite"),
    ({1: "x"}, "payload_non_str_key"),
    ({"ok": {2: "y"}}, "payload_non_str_key"),
    ({"s": "\ud800"}, "payload_bad_unicode"),
    ({"o": object()}, "payload_unserializable"),
    ({"t": (1, 2)}, None),          # tuple 是合法 JSON 数组,不该被拒
])
def test_非标准JSON的payload在进锁前就被拒(tmp_path, payload, code):
    if code is None:
        A.append_event(tmp_path, "k", payload)
        assert A.read_events(tmp_path)[0]["payload"]["t"] == [1, 2], "tuple 落盘应成数组"
        return
    with pytest.raises(A.AuditEventError) as e:
        A.append_event(tmp_path, "k", payload)
    assert e.value.code == code, (e.value.code, str(e.value))
    assert not _events_file(tmp_path).exists(), "被拒的事件不该留下文件"


def test_写出去的行是严格JSON_没有NaN方言(tmp_path):
    """NaN/Infinity 是 Python 方言:自己读得回来,严格解析器读不了。"""
    A.append_event(tmp_path, "k", {"msg": "含中文", "n": 3, "f": 1.5, "b": True, "z": None})
    line = _lines(tmp_path)[0].decode("utf-8")
    assert "NaN" not in line and "Infinity" not in line
    json.loads(line, parse_constant=_no_constants)      # 有 NaN 就抛


# ── 返工 C-1:单行长度上限 ──────────────────────────────────────────────────
def test_单行超过上限直接拒绝(tmp_path):
    big = {"blob": "x" * (A.MAX_EVENT_BYTES + 100)}
    with pytest.raises(A.AuditEventError) as e:
        A.append_event(tmp_path, "k", big)
    assert e.value.code == "event_too_large"
    assert not _events_file(tmp_path).exists()


def test_贴上限的事件仍能写且不拖慢下一次追加(tmp_path):
    """上限的意义:任何一条事件都装得进 `_TAIL_WINDOW`,追加永远是 O(1) 读尾。"""
    pad = A.MAX_EVENT_BYTES - 400
    A.append_event(tmp_path, "k", {"blob": "x" * pad})
    assert len(_lines(tmp_path)[0]) + 1 <= A.MAX_EVENT_BYTES
    assert A._fast_tip(_events_file(tmp_path)) is not None, "快路径读不到链尾 ⇒ 退化成全文扫描"
    A.append_event(tmp_path, "k", {"i": 2})
    assert A.verify_chain(tmp_path)["ok"] is True


# ── 返工 C-2:锁目录不许静默退到临时目录 ────────────────────────────────────
def test_锁目录退到临时目录就拒绝追加(tmp_path, monkeypatch):
    """`writelock` 对普通写锁可以"宁可少一层保护也别让书只读";审计链不行 ——
    两个写者各拿一把不同的锁,就是两个 writer,链会真写坏。"""
    from loom import writelock
    monkeypatch.setattr(writelock, "_lock_base",
                        lambda: Path(tempfile.gettempdir()) / "loom-locks")
    with pytest.raises(A.AuditLockError) as e:
        A.append_event(tmp_path, "k", {"i": 1})
    assert "临时目录" in str(e.value), str(e.value)
    assert not _events_file(tmp_path).exists()


# ── 返工 B-1:三态(clean / recovered / tampered)────────────────────────────
def test_三态_记账前后与再来一条新的(tmp_path):
    """① 干净 → clean；② 未记账坏行 → tampered；③ recover 后 → recovered(ok=true)；
    ④ 再来一条新的坏行 → 又 tampered。这四步就是"告警灯不会长亮"的证明。"""
    for i in range(3):
        A.append_event(tmp_path, "k", {"i": i})
    v = A.verify_chain(tmp_path)
    assert (v["status"], v["ok"], v["bad_lines"]) == ("clean", True, [])

    p = _events_file(tmp_path)
    p.write_bytes(p.read_bytes() + b'{"junk": \n')
    v = A.verify_chain(tmp_path)
    assert (v["status"], v["ok"]) == ("tampered", False)
    assert (v["first_bad_line"], v["first_bad_seq"]) == (4, 4)
    assert v["unrecovered_lines"] == [4] and v["recovered_lines"] == []

    assert A.recover(tmp_path)["appended"] == 1
    v = A.verify_chain(tmp_path)
    # 第三轮 P0:recovered 也**不**是 ok=True —— 记账是链内事件,没有链外凭据。
    assert (v["status"], v["ok"]) == ("recovered", False)
    assert v["bad_lines"] == [4] and v["recovered_lines"] == [4]
    assert v["unrecovered_lines"] == []
    assert v["first_bad_seq"] is None, "已记账的坏行不该再报 first_bad_seq"
    assert "已记账" in v["reason"], v["reason"]

    p.write_bytes(p.read_bytes() + b'{"junk2": \n')
    v = A.verify_chain(tmp_path)
    assert (v["status"], v["ok"]) == ("tampered", False)
    assert v["recovered_lines"] == [4] and v["unrecovered_lines"] == [6]
    assert v["first_bad_seq"] == 5, v["first_bad_seq"]


def test_内容被改仍然一定是_tampered(tmp_path):
    """记账只免"读不出来的坏行";内容被改(hash_mismatch)永远是真告警。"""
    for i in range(3):
        A.append_event(tmp_path, "k", {"i": i})
    p = _events_file(tmp_path)
    lines = p.read_bytes().split(b"\n")
    b = bytearray(lines[1])
    b[b.find(b'"i":1') + 4] = ord("7")
    lines[1] = bytes(b)
    p.write_bytes(b"\n".join(lines))
    out = A.recover(tmp_path)                 # 调 recover 也不许把篡改洗白
    assert out["appended"] == 0, "recover 竟然给『内容被改』的行记了账 —— 一吹就灭的告警灯"
    assert out["unrecoverable"] == [2]
    v = A.verify_chain(tmp_path)
    assert v["status"] == "tampered", v
    assert v["ok"] is False
    assert v["recovered_lines"] == [] and v["unrecovered_lines"] == [2]


# ── 返工 B-4:恢复必须有真入口 ─────────────────────────────────────────────
def test_ensure_healthy_先记账再报状态(tmp_path):
    A.append_event(tmp_path, "k", {"i": 0})
    p = _events_file(tmp_path)
    p.write_bytes(p.read_bytes() + b"garbage\n")
    out = A.ensure_healthy(tmp_path)
    assert out["appended"] == 1
    assert (out["status"], out["ok"], out["bad_lines"]) == ("recovered", False, [2])
    again = A.ensure_healthy(tmp_path)
    assert again["appended"] == 0 and again["status"] == "recovered"


def test_每进程首次追加前会自动结清旧账(tmp_path, monkeypatch):
    """B-4 的另一半:不显式调 ensure_healthy 时,首次追加也得把旧账记上。"""
    A.append_event(tmp_path, "k", {"i": 0})
    p = _events_file(tmp_path)
    p.write_bytes(p.read_bytes() + b"crash junk\n")
    monkeypatch.setattr(A, "_healthy_roots", set())      # 装作"新起的进程"
    A.append_event(tmp_path, "k", {"i": 1})
    assert [e["kind"] for e in A.read_events(tmp_path)] == ["k", "recovery", "k"]
    assert A.verify_chain(tmp_path)["status"] == "recovered"


def test_懒恢复每进程每root只做一次(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "_healthy_roots", set())
    calls = []
    real = A.recover

    def counting(root):
        calls.append(str(root))
        return real(root)

    monkeypatch.setattr(A, "recover", counting)
    for i in range(3):
        A.append_event(tmp_path, "k", {"i": i})
    assert len(calls) == 1, f"恢复了 {len(calls)} 次 —— 每次追加都会变成 O(全文)"


# ── 返工 E-2:真·短写(不是手工塞半行)──────────────────────────────────────
_CHILD_SHORT = r'''
import os, sys
from loom import auditlog as A
root, n, cut = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
real_write = os.write
state = {"calls": 0}


def short_write(fd, data):
    if b'"event_seq"' in data:             # 只数「我们自己的事件行」,别把别的 write 算进来
        state["calls"] += 1
        if state["calls"] == n + 1:      # 写第 n+1 条那一次
            real_write(fd, data[:cut])   # 只落前半截
            os._exit(9)                  # 连 fsync 都没走到
    return real_write(fd, data)


os.write = short_write
for i in range(n + 1):
    A.append_event(root, "short", {"i": i, "note": "真短写用例"})
'''


def test_真短写_写到一半进程硬死(tmp_path):
    """E-2:patch `os.write` 只写前 cut 字节后 `os._exit(9)` —— 盘上留下真正的半行。"""
    r = _child(_CHILD_SHORT, tmp_path, 3, 40, expect=None)
    assert r.returncode == 9, "孩子该被硬杀"
    p = _events_file(tmp_path)
    before = p.read_bytes()
    assert not before.endswith(b"\n"), "场景没构造出来:没留下半行"

    fold = A.replay(tmp_path)
    assert fold["events"] == 3, f"前 3 条应当完整落盘,实际 {fold['events']}"
    assert fold["bad_lines"] == [4]

    v = A.verify_chain(tmp_path)
    assert (v["status"], v["ok"]) == ("tampered", False)
    assert v["unrecovered_lines"] == [4] and v["first_bad_seq"] == 4

    assert A.recover(tmp_path)["appended"] == 1
    _prefix_untouched(before, p.read_bytes())
    v = A.verify_chain(tmp_path)
    assert (v["status"], v["ok"], v["recovered_lines"]) == ("recovered", False, [4])


# ── 需求方 2026-12-11 补钉:「跳过垃圾行」不许变成「断链也能接」────────────────
def test_整行删除会被prev_hash检出(tmp_path):
    """删掉一整条(不是改坏)⇒ 下一条的 prev_hash 对不上 ⇒ prev_hash_mismatch。

    这条钉的是「跳过只在语义上成立,不是在字节上糊过去」:删行之后没有半行可跳过,
    链上就是实打实少了一节。"""
    for i in range(4):
        A.append_event(tmp_path, "k", {"i": i})
    p = _events_file(tmp_path)
    lines = p.read_bytes().split(b"\n")[:-1]
    del lines[1]                                  # 第 2 条整行删掉
    p.write_bytes(b"\n".join(lines) + b"\n")

    v = A.verify_chain(tmp_path)
    assert (v["status"], v["ok"]) == ("tampered", False), v
    assert v["reason"].endswith("[prev_hash_mismatch]"), v["reason"]
    assert v["first_bad_line"] == 2 and v["first_bad_seq"] == 2
    assert v["skipped_lines"] == [], "整行删除不是「读不出来的坏行」,不该被当成跳过"


def test_改坏一行再把下一行重接回前面仍然tampered(tmp_path):
    """半吊子重接:第 3 行改坏 + 第 4 行 prev_hash 改指第 2 行(只改 prev,不改 seq)。

    第 3 行确实会被当"结构坏行"跳过,但第 4 行的 seq=4 接不上 last_seq(2)+1=3,
    于是 seq_mismatch —— 「自洽的重接」只能重接 prev_hash,接不上序号。"""
    for i in range(4):
        A.append_event(tmp_path, "k", {"i": i})
    p = _events_file(tmp_path)
    lines = p.read_bytes().split(b"\n")[:-1]
    second_hash = json.loads(lines[1].decode("utf-8"))["event_hash"]
    lines[2] = b'{"half": '                       # 第 3 行改坏
    obj4 = json.loads(lines[3].decode("utf-8"))
    obj4["prev_hash"] = second_hash               # 第 4 行重接到第 2 行
    obj4["event_hash"] = A.event_hash_of(obj4)    # 顺手重算,让它自证通过
    lines[3] = json.dumps(obj4, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    p.write_bytes(b"\n".join(lines) + b"\n")

    v = A.verify_chain(tmp_path)
    assert (v["status"], v["ok"]) == ("tampered", False)
    assert v["skipped_lines"] == [3]

    # 就算把「读不出来的第 3 行」记上账,重接也仍然要被抓住
    out = A.recover(tmp_path)
    assert out["appended"] == 1
    v = A.verify_chain(tmp_path)
    assert v["status"] == "tampered", v
    assert v["reason"].endswith("[seq_mismatch]"), v["reason"]
    assert v["first_bad_line"] == 4 and v["first_bad_seq"] == 3


def test_内容被改之后的连接明说不可验(tmp_path):
    """`checked` 单独一个数会被误读成「全都可信」。被改之后的孤立行必须列进
    `unverifiable_links`,让调用方看得见「这几条我没能证明它接在前面」。"""
    for i in range(4):
        A.append_event(tmp_path, "k", {"i": i})
    p = _events_file(tmp_path)
    lines = p.read_bytes().split(b"\n")
    b = bytearray(lines[1])
    b[b.find(b'"i":1') + 4] = ord("7")            # 改第 2 行内容,不重算 hash
    lines[1] = bytes(b)
    p.write_bytes(b"\n".join(lines))

    v = A.verify_chain(tmp_path)
    assert v["status"] == "tampered"
    assert v["checked"] == 1, "只有第 1 条是完整链校验通过的"
    assert v["unverifiable_links"] == [{"line": 3, "event_seq": 3},
                                       {"line": 4, "event_seq": 4}], v["unverifiable_links"]
    assert v["skipped_lines"] == [], "内容被改不是「跳过」,是「断了」"


def test_干净时两个新键都是空的(tmp_path):
    for i in range(3):
        A.append_event(tmp_path, "k", {"i": i})
    v = A.verify_chain(tmp_path)
    assert v["skipped_lines"] == [] and v["unverifiable_links"] == []
    assert v["checked"] == 3


# ── 第三轮 P0:ok 只认 clean;recovery 是保留名;记账不可信 ──────────────────
def test_公开API写不了recovery_洗白路被关掉(tmp_path):
    """审查的原样复现:改内容 → 用公开 API 写一条"认账" → 洗白。
    现在这条路必须被堵死(R3-1a),而且被拒之后不留任何痕迹。"""
    for i in range(4):
        A.append_event(tmp_path, "finding", {"ch": i + 1}, actor="reviewer")
    p = _events_file(tmp_path)
    lines = p.read_bytes().split(b"\n")
    b = bytearray(lines[1])
    b[b.find(b'"ch":2') + 5] = ord("9")            # 改第 2 行内容
    lines[1] = bytes(b)
    p.write_bytes(b"\n".join(lines))
    bad = p.read_bytes().split(b"\n")[1]

    assert A.verify_chain(tmp_path)["status"] == "tampered"
    before = p.read_bytes()
    with pytest.raises(A.AuditEventError) as e:
        A.append_event(tmp_path, "recovery",
                       {"bad_line_no": 2,
                        "raw_sha256": hashlib.sha256(bad).hexdigest(),
                        "reason": "bad_json"},     # 谎报成结构坏行也没用
                       actor="system")
    assert e.value.code == "reserved_kind", e.value.code
    assert p.read_bytes() == before, "被拒的伪造不该落盘"

    v = A.verify_chain(tmp_path)
    assert (v["status"], v["ok"]) == ("tampered", False)


def test_就算盘上有认账事件_ok也不会变真(tmp_path):
    """就算有人(哪怕是内部的 recover)已经记过账,`ok` 也不许变真 —— 记账没有链外凭据。
    这条是第三轮 P0 的核心:recovered 只给人看,不给程序当闸。"""
    A.append_event(tmp_path, "k", {"i": 0})
    p = _events_file(tmp_path)
    p.write_bytes(p.read_bytes() + b'{"half": \n')     # 第 2 行结构坏行
    A.recover(tmp_path)                                  # 正经记账
    v = A.verify_chain(tmp_path)
    assert v["status"] == "recovered"
    assert v["ok"] is False, "recovered 还是 ok=True 的话,攻击者写一条 recovery 就洗白了"
    assert v["recovered_lines"] == [2]


def test_ok只在clean时为真(tmp_path):
    for i in range(3):
        A.append_event(tmp_path, "k", {"i": i})
    assert A.verify_chain(tmp_path)["ok"] is True
    p = _events_file(tmp_path)
    p.write_bytes(p.read_bytes() + b"junk\n")
    assert A.verify_chain(tmp_path)["ok"] is False
    A.recover(tmp_path)
    v = A.verify_chain(tmp_path)
    assert (v["status"], v["ok"]) == ("recovered", False)


def test_ok为真时两个风险键必须都空(tmp_path):
    """R3-5:`ok=True` 与 `skipped_lines` / `unverifiable_links` 非空**不能共存**。"""
    cases = []
    A.append_event(tmp_path, "k", {"i": 0})
    cases.append(A.verify_chain(tmp_path))                       # clean
    p = _events_file(tmp_path)
    p.write_bytes(p.read_bytes() + b"garbage\n")
    cases.append(A.verify_chain(tmp_path))                       # 有跳过行
    A.recover(tmp_path)
    cases.append(A.verify_chain(tmp_path))                       # 记账后(仍非 clean)
    for v in cases:
        if v["ok"]:
            assert v["status"] == "clean"
            assert v["skipped_lines"] == [] and v["unverifiable_links"] == []
        else:
            assert (v["skipped_lines"] or v["unverifiable_links"]
                    or v["bad_lines"]), "ok=False 却拿不出任何理由"


# ── 第三轮 P1 ──────────────────────────────────────────────────────────────
def test_重放只折连续段_伪造的seq顶不到链尾(tmp_path):
    """R3-2:手工伪造一行自证合法但 seq=99 的记录,不能污染 replay 的业务读数。"""
    for i in range(3):
        A.append_event(tmp_path, "finding", {"i": i}, actor="reviewer")
    p = _events_file(tmp_path)
    fake = A._make_record(99, "b" * 64, "finding", {"i": "forged"}, "attacker")
    p.write_bytes(p.read_bytes() + A._encode(fake))

    fold = A.replay(tmp_path)
    assert fold["replayed_last_seq"] == 3, "被伪造的 seq=99 顶到链尾了"
    assert fold["last_seq"] == 3
    assert "attacker" not in fold["by_actor"], fold["by_actor"]
    assert fold["events"] == 3 and fold["unverified"] == 1
    assert fold["bad_lines"] == [4]


def test_read_events明确不验链(tmp_path):
    """R3-2 的另一半:read_events 只解析。文档写死它不可信,这里钉住它确实会把伪造行交出来
    —— 以免有人以为"能读出来"就是"可信"。"""
    for i in range(2):
        A.append_event(tmp_path, "k", {"i": i})
    p = _events_file(tmp_path)
    fake = A._make_record(99, "b" * 64, "k", {"i": "forged"}, "attacker")
    p.write_bytes(p.read_bytes() + A._encode(fake))
    assert [e["event_seq"] for e in A.read_events(tmp_path)] == [1, 2, 99]
    assert A.verify_chain(tmp_path)["ok"] is False


def test_recover与verify对同一行结论一致(tmp_path):
    """R3-3:两处必须共用一套判定。改内容(无记账资格)与结构坏行(可记账)各验一次。"""
    A.append_event(tmp_path, "k", {"i": 0})
    A.append_event(tmp_path, "k", {"i": 1})
    p = _events_file(tmp_path)
    lines = p.read_bytes().split(b"\n")
    b = bytearray(lines[1])
    b[b.find(b'"i":1') + 4] = ord("7")            # 内容被改
    lines[1] = bytes(b)
    p.write_bytes(b"\n".join(lines))          # join 已经以空串结尾 ⇒ 自带收尾换行,别再加

    rep = A.recover(tmp_path)
    v = A.verify_chain(tmp_path)
    assert rep["appended"] == 0 and rep["unrecoverable"] == [2]
    assert v["status"] == "tampered" and v["unrecovered_lines"] == [2]

    # 再来一条结构坏行:两边都说它"可记账"
    p.write_bytes(p.read_bytes() + b"garbage\n")
    rep2 = A.recover(tmp_path)
    v2 = A.verify_chain(tmp_path)
    assert rep2["appended"] == 1 and rep2["unrecoverable"] == [2], rep2
    assert v2["recovered_lines"] == [3] and v2["unrecovered_lines"] == [2]


def test_checked只数业务事件_记账单列(tmp_path):
    """R3-4:5 条业务 + 1 条记账,不许报成 checked=6。"""
    for i in range(5):
        A.append_event(tmp_path, "note", {"i": i})
    p = _events_file(tmp_path)
    p.write_bytes(p.read_bytes() + b"junk\n")
    A.recover(tmp_path)
    v = A.verify_chain(tmp_path)
    assert v["checked"] == 5, f"把记账事件算进业务条数了:checked={v['checked']}"
    assert v["recovery_events"] == 1
    assert A.replay(tmp_path)["recovery_events"] == 1


def test_尾部删除不可检出_这是留给锚点的边界(tmp_path):
    """R3-6:**不是 bug,是文档写明的边界**。删掉最后一条,剩下的前缀完全自洽。
    钉住它,是为了以后没人把它当"能修的缺陷"改坏别的东西;同时钉住锚点接口:
    `last_event_hash` 变了 —— 这正是外部留档(S7 回执)能比出来的那一个值。"""
    recs = [A.append_event(tmp_path, "k", {"i": i}) for i in range(4)]
    lost_hash = recs[-1]["event_hash"]
    p = _events_file(tmp_path)
    lines = p.read_bytes().split(b"\n")[:-1]
    p.write_bytes(b"\n".join(lines[:-1]) + b"\n")     # 删最后一条

    v = A.verify_chain(tmp_path)
    assert (v["status"], v["ok"]) == ("clean", True), "链内校验看不出尾部删除 —— 这正是边界"
    assert v["last_seq"] == 3
    assert v["last_event_hash"] != lost_hash, "锚点接口必须能看出链尾变了"


# ── 第三轮 A-1 补漏 + 两条 P2:一律在**进锁之前**抛 ─────────────────────────
def _bomb_lock(monkeypatch):
    """把 FileLock 换成"一构造就炸"的替身:用来钉住"校验发生在进锁之前"。"""
    class _Bomb:
        def __init__(self, *a, **k):
            raise AssertionError("先在 _encode 里才炸 = 校验做晚了:锁已经被拿到")

    monkeypatch.setattr(A, "FileLock", _Bomb)


def test_键里的孤立代理字符在进锁之前就抛(tmp_path, monkeypatch):
    """A-1 只做了一半:键分支原来只查 `isinstance(k, str)`,没查能不能编码 ——
    于是 `UnicodeEncodeError` 在 `_encode`(已进锁)才抛。这条钉住它现在进锁前就抛。"""
    _bomb_lock(monkeypatch)
    with pytest.raises(A.AuditEventError) as e:
        A.append_event(tmp_path, "k", {"\ud800": 1})
    assert e.value.code == "payload_bad_unicode", e.value.code
    assert not _events_file(tmp_path).exists()


def test_深层键里的代理字符也挡得住(tmp_path):
    with pytest.raises(A.AuditEventError) as e:
        A.append_event(tmp_path, "k", {"ok": [{"deep": [{"a\ud800": 1}]}]})
    assert e.value.code == "payload_bad_unicode"


def test_kind与actor在进锁之前就被校验(tmp_path, monkeypatch):
    """P2:actor 非字符串会静默落成一条坏行;kind/actor 里的孤立代理字符同样会在
    `_encode` 才炸。两者都必须在进锁前拦住。"""
    _bomb_lock(monkeypatch)
    cases = [
        ({"kind": 123}, "bad_kind"),
        ({"kind": "\ud800"}, "kind_bad_unicode"),
        ({"kind": "ok", "actor": 123}, "actor_not_str"),
        ({"kind": "ok", "actor": "   "}, "bad_actor"),
        ({"kind": "ok", "actor": "\ud800"}, "actor_bad_unicode"),
    ]
    for kw, code in cases:
        kind = kw.pop("kind", "k")
        with pytest.raises(A.AuditEventError) as e:
            A.append_event(tmp_path, kind, {"i": 1}, **kw)
        assert e.value.code == code, (kw, e.value.code)
    assert not _events_file(tmp_path).exists()


def test_合法事件照常写_校验没把正常路径挡掉(tmp_path):
    rec = A.append_event(tmp_path, "finding", {"ch": 1, "note": "中文没问题"},
                         actor="审稿-连续性")
    assert rec["actor"] == "审稿-连续性"
    assert A.verify_chain(tmp_path)["ok"] is True


# ── 第四轮 B:四条收尾 P2 ───────────────────────────────────────────────────
def test_末行被改时两个风险键都空但ok为假(tmp_path):
    """R4B-1 的反例,也是那条等价式为什么必须分开写两个方向:
    末行内容被改 ⇒ tampered / ok=False,而 skipped_lines 与 unverifiable_links **都是空的**
    (它后面没有行了,没有"接不上的连接"可报)。照"两键都空即可信"实现调用方会直接踩坑。"""
    for i in range(3):
        A.append_event(tmp_path, "k", {"i": i})
    p = _events_file(tmp_path)
    lines = p.read_bytes().split(b"\n")
    b = bytearray(lines[2])                       # 改**最后一条**
    b[b.find(b'"i":2') + 4] = ord("7")
    lines[2] = bytes(b)
    p.write_bytes(b"\n".join(lines))

    v = A.verify_chain(tmp_path)
    assert (v["status"], v["ok"]) == ("tampered", False)
    assert v["skipped_lines"] == [] and v["unverifiable_links"] == []
    assert v["bad_lines"] == [3], "理由在 bad_lines 上,不在两个风险键上"
    # 真正的等价式
    assert v["ok"] is (v["status"] == "clean") is (v["bad_lines"] == [])


def test_replay的events只数业务事件(tmp_path):
    """R4B-3:5 条业务 + 1 条记账,`events` 必须是 5 不是 6(与 verify 的 checked 对齐)。"""
    for i in range(5):
        A.append_event(tmp_path, "note", {"i": i}, actor="reviewer")
    p = _events_file(tmp_path)
    p.write_bytes(p.read_bytes() + b"junk\n")
    A.recover(tmp_path)

    fold = A.replay(tmp_path)
    assert fold["events"] == 5, f"把记账事件数进业务了:events={fold['events']}"
    assert fold["recovery_events"] == 1
    assert "recovery" not in fold["by_kind"], fold["by_kind"]
    assert fold["by_actor"] == {"reviewer": 5}
    assert fold["replayed_last_seq"] == 6, "链尾(含记账)仍是 6"


def test_带空白或NUL的recovery都被拒(tmp_path):
    """R4B-4 + 冻结前补钉:`reserved_kind` 用 `kind.strip()`;NUL 由 `_check_text` 单独拒
    (`bad_control_char`)—— 判据是"拒绝 NUL",不是再 strip 一层:strip 只管首尾,
    中间的 `reco\\x00very` 照样过,而归一化会让两条不同的原始字节变成同一条记录。"""
    for kind in ("recovery ", " recovery", "\trecovery\n", "recovery  "):
        with pytest.raises(A.AuditEventError) as e:
            A.append_event(tmp_path, kind, {"bad_line_no": 1, "raw_sha256": "0" * 64,
                                            "reason": "bad_json"})
        assert e.value.code == "reserved_kind", (repr(kind), e.value.code)

    # NUL:首尾、中间、以及普通 kind 里带 NUL,一律 bad_control_char
    for kind in ("recovery\x00", "\x00recovery", "reco\x00very", "finding\x00"):
        with pytest.raises(A.AuditEventError) as e:
            A.append_event(tmp_path, kind, {"i": 1})
        assert e.value.code == "bad_control_char", (repr(kind), e.value.code)
    with pytest.raises(A.AuditEventError) as e:
        A.append_event(tmp_path, "k", {"i": 1}, actor="agent\x00x")
    assert e.value.code == "bad_control_char", e.value.code
    assert not _events_file(tmp_path).exists()

    # 正控:不带 NUL 的照常写
    assert A.append_event(tmp_path, "finding", {"i": 1})["event_seq"] == 1


def test_大写RECOVERY照旧放行但洗不白(tmp_path):
    """需求裁定:大小写不扩。放行是既定行为,但要钉住它**洗不白** —— `_recovered_keys`
    只认精确串,两边判据对称。

    坏行必须插在**中间**:插在尾部的话,下一条追加会先触发链尾自动记账,结论就被带偏了
    (这条一开始就是这么写错的,记一笔)。"""
    for i in range(3):
        A.append_event(tmp_path, "k", {"i": i})
    p = _events_file(tmp_path)
    lines = p.read_bytes().split(b"\n")
    junk = b'{"half": '
    lines.insert(1, junk)                        # 第 2 行是坏行,尾行仍是合法事件
    p.write_bytes(b"\n".join(lines))
    assert A.verify_chain(tmp_path)["status"] == "tampered"

    A.append_event(tmp_path, "RECOVERY",
                   {"bad_line_no": 2, "raw_sha256": A._sha256(junk),
                    "reason": "bad_json"}, actor="system")
    v = A.verify_chain(tmp_path)
    assert (v["status"], v["ok"]) == ("tampered", False), "大写 RECOVERY 竟然被当成记账了"
    assert v["recovered_lines"] == [] and v["unrecovered_lines"] == [2]
