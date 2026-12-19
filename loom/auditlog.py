"""审查图景事件日志:append-only + 线性 hash 链(0.9.1 ① 的 S1–S5)。

**为什么需要它**:审查图景要能回答「这条结论是怎么来的」。派生索引(章状态、覆盖率
bitmap 那些)随时可以重算,但**事件本身不可重建** —— 所以事件是唯一真相,索引只是
它的折叠。0.9.1 之前这类账散在 `.任务状态/`、`.伙伴对话/` 里,语义各不相同,且都能被
整文件重写;这里给审查过程单独记一本**只追加、链式自证**的账。

**它证明什么、不证明什么**(交接件 §5.4,写进代码防误用):
- 证明:已记录历史的一致性与 append-only —— 单行改一个字节就能被 §verify_chain 检出。
- **不证明**:整链重算(纯链内校验检不出,**必须靠 Merkle + STH + 锚文件**,那是 S6–S8)。
- **更不证明**「该查的格子都查了」:完整性由 coverage bitmap / expected_cells 承担(②的事)。
  别把这里当「审查做全了」的证据。

**格式(下游按它接 Merkle,先冻结)**:每行一条 JSON:
    {"event_seq": int, "prev_hash": hex64, "event_hash": hex64,
     "created_at": ISO8601, "kind": str, "actor": str, "payload": {...}}
    event_hash = sha256(prev_hash + "\\n" + canonical_json)
    canonical_json = json.dumps({event_seq, created_at, kind, actor, payload},
                                sort_keys=True, separators=(",", ":"), ensure_ascii=False)
创世:prev_hash = "0"*64,event_seq = 1。

**写盘为什么不用 atomic_write_text**:那是「整文件替换」,对 append-only 日志等于把历史
重写一遍(还会把并发追加挤掉)。这里一律 O_APPEND + **单次 os.write 写整行** + fsync:
要么整行在盘上,要么干脆没有这行;半行属于崩溃残留,由坏行隔离记账,不删原文。

**锁**:复用 `writelock.FileLock`(OS 级文件锁,跨进程有效),但用**独立的锁名**
`auditlog` —— 不能借写锁:织章要持写锁几分钟,审查事件是毫秒级追加,借它会被长任务卡死。
锁目录**不接受** `writelock` 的静默回退:一旦退到系统临时目录,两个写者会各拿一把不同的锁,
这里直接 `AuditLockError`(见 `_assert_lock_dir_is_canonical`)。

**三个对外状态**:`verify_chain()["status"]` 是 `clean` / `recovered`(坏行都已记账)/
`tampered`(有未记账的坏行)。**`ok` 只有 `clean` 才为 True** —— 第三轮 P0 之后,
"已记账"不再能让 `ok` 变真:记账事件本身就是链内的一条,没有链外凭据,攻击者用公开 API
写一条就能造出来。所以 **S6–S8 把 recovery 纳入 Merkle + 锚点覆盖之前,`status=recovered`
不得被当作可信状态**,它只表示"有一条已知损坏,请人来看"。

坏行按 W0 硬约束**留在原处不删**,所以"有没有坏行"本身不是判据 —— 对**人**而言判据是
"这条坏行记没记过账";对**程序**而言判据只有 `ok`。`recover()` 只给「读都读不出来」的行
(bad_utf8 / bad_json / bad_record,崩溃残留)记账,**绝不给「内容被改」的行记账** ——
篡改只能由人处理,代码不许自己赦免。

**边界(不许假装能修)**:无外部锚点时,**尾部删除不可检出** —— 删掉最后 N 条,剩下的前缀
完全自洽。`last_seq` / `last_event_hash` 是留给外部锚点(S7 回执 / 作者离线留档)的接口。

恢复触发点只有两个:`append_event` 的每进程首次懒恢复,或调用方显式 `ensure_healthy`
(「书本打开时」那个钩子留给 0.9.2 的审计 UI,现在不假装有)。
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import paths
from .writelock import FileLock, lock_path

# ── 契约常量 ───────────────────────────────────────────────────────────────
GENESIS_PREV = "0" * 64        # 创世前驱(Merkle/consistency proof 会认这个值)
LOCK_KIND = "auditlog"         # 与 "write" 分开:审查追加绝不排队等织章
FIELDS = ("event_seq", "prev_hash", "event_hash", "created_at", "kind", "actor", "payload")
# 进 hash 的只有这五个(event_hash / prev_hash 不在 canonical 里,prev_hash 单独做前缀)
_HASHED = ("event_seq", "created_at", "kind", "actor", "payload")

LOCK_WAIT_DEFAULT = 30.0       # 秒:追加是毫秒级活,30 秒还拿不到锁一定有别的进程卡死了
# 单行上限(含行尾换行)。**必须 ≤ 快路径的读取窗口**,否则一条长事件会让「每次追加」
# 退化成「整文件扫描两次」(先 _fast_tip 读不到 → _scan 全量)。超限直接拒,不静默变慢。
MAX_EVENT_BYTES = 64 * 1024
_TAIL_WINDOW = MAX_EVENT_BYTES
_HEX = frozenset("0123456789abcdef")

# verify_chain 的三态:干净 / 只有已记账的坏行 / 有未记账的坏行(＝真篡改)
STATUS_CLEAN = "clean"
STATUS_RECOVERED = "recovered"
STATUS_TAMPERED = "tampered"

# 「结构坏行」的三种 code:这行读都读不出来,链可以**跳过它继续接上一条有效记录**
# (插入一条垃圾行不该让后面整段历史失去校验)。内容被改(hash_mismatch)则不在此列。
_STRUCTURAL_BAD = frozenset({"bad_utf8", "bad_json", "bad_record"})


class AuditLockError(RuntimeError):
    """拿不到事件日志的写锁(另一进程正持有 / 锁文件不可用 / 锁目录退到临时目录)。

    刻意**不**降级为「无锁直接写」:单 writer 是这张表唯一的完整性保证,
    拿不到锁时必须失败,让调用方知道这条事件没记上。
    """


class AuditEventError(ValueError):
    """这条事件**不能记**(payload 里塞了非标准 JSON / 单行超长 / kind 为空)。

    与 `AuditLockError` 分开:前者说"事件不合规",后者说"现在写不了"。继承 ValueError
    是为了让既有的 `except ValueError` 还能兜住。`code` 给调用方判别,别解析文案。
    """

    def __init__(self, message: str, *, code: str = "bad_event") -> None:
        super().__init__(message)
        self.code = code


# ── 小工具 ─────────────────────────────────────────────────────────────────
def events_path(root: Path | str) -> Path:
    """这本书的事件日志文件路径(目录不存在时由写入侧创建)。"""
    return paths.audit_events_path(root)


def canonical_json(rec: dict) -> str:
    """进 hash 的那段规范 JSON。**别改**:改了这个,盘上已有的每条链全断。"""
    return json.dumps({k: rec[k] for k in _HASHED},
                      sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def event_hash_of(rec: dict) -> str:
    """event_hash = sha256(prev_hash + "\\n" + canonical_json)。"""
    body = f'{rec["prev_hash"]}\n{canonical_json(rec)}'
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _now() -> str:
    """ISO8601 UTC,毫秒精度。**存进去就不再变**——它是被 hash 覆盖的数据,不是取数时刻。"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _is_hex64(v) -> bool:
    return isinstance(v, str) and len(v) == 64 and all(c in _HEX for c in v)


# ── payload 的「能不能进标准 JSON」检查(A-1)────────────────────────────────
# 为什么要在**进锁之前**查:Python 的 json 默认会把 NaN/Infinity 写成 `NaN`/`Infinity`,
# 自己读得回来、严格解析器读不了 —— 那会写出一条"只有 Python 认"的事件,污染整条链;
# 孤立代理字符则会在编码成 UTF-8 时抛 UnicodeEncodeError,而那时行已经进锁了。
def _check_payload(payload) -> None:
    if not isinstance(payload, dict):
        raise AuditEventError("事件的 payload 得是 dict。", code="payload_not_object")
    _check_json_node(payload, "")


def _check_text(v, field: str) -> None:
    """kind / actor 这类**顶层字符串**也要过同一道闸:非字符串、空、或含孤立代理字符,
    一旦放进去就会在 `_encode` 里炸 —— 而那时锁已经拿到了(违反"进锁之前就抛"的承诺)。"""
    if not isinstance(v, str):
        raise AuditEventError(f"事件的 {field} 得是字符串,拿到的是 {type(v).__name__}。",
                              code=f"{field}_not_str")
    if not v.strip():
        raise AuditEventError(f"事件的 {field} 不能是空字符串。", code=f"bad_{field}")
    if "\x00" in v:
        # 不是安全问题(它洗不白),是**同一个字节序列在不同工具里显示成不同内容**的问题:
        # 查看器遇到 \0 常截断显示 ⇒ 人看到 "recovery",代码里却是另一个值;grep/jq/编辑器
        # 各有各的处理。审计链要求"一条记录在任何人眼里都是同一条记录",所以直接拒。
        # 用拒绝而不是 strip("\x00"):strip 只管首尾,"reco\x00very" 照样过;且归一化会让
        # 两条不同的原始字节变成同一条记录,那更糟。
        raise AuditEventError(
            f"事件的 {field} 里有 NUL 字符(\\x00):不同工具会把它显示成不同内容,审计记录不受理。",
            code="bad_control_char")
    try:
        v.encode("utf-8")
    except UnicodeEncodeError:
        raise AuditEventError(f"事件的 {field} 里有孤立代理字符(不是合法 UTF-8)。",
                              code=f"{field}_bad_unicode") from None


def _check_json_node(v, path: str) -> None:
    if isinstance(v, dict):
        for k, sub in v.items():
            if not isinstance(k, str):
                raise AuditEventError(
                    f"payload 的键必须是字符串:{path or '<root>'} 里出现了 {type(k).__name__} 键",
                    code="payload_non_str_key")
            # 键也要**能编码**:只查 isinstance 是不够的 —— 键里塞一个孤立代理字符,
            # 会在 _encode 的 utf-8 编码处抛 UnicodeEncodeError,而那里已经进锁了。
            try:
                k.encode("utf-8")
            except UnicodeEncodeError:
                raise AuditEventError(
                    f"payload 的键里有孤立代理字符(不是合法 UTF-8):"
                    f"{path or '<root>'} 下的 {k!r}", code="payload_bad_unicode") from None
            _check_json_node(sub, f"{path}.{k}" if path else k)
    elif isinstance(v, (list, tuple)):
        for i, sub in enumerate(v):
            _check_json_node(sub, f"{path}[{i}]")
    elif isinstance(v, str):
        try:
            v.encode("utf-8")
        except UnicodeEncodeError:
            raise AuditEventError(
                f"payload 里有孤立代理字符(不是合法 UTF-8):{path or '<root>'}",
                code="payload_bad_unicode") from None
    elif isinstance(v, float):
        if v != v or v in (float("inf"), float("-inf")):
            raise AuditEventError(
                f"payload 里有 NaN/Infinity(写出去就不是标准 JSON):{path or '<root>'}",
                code="payload_non_finite")
    elif v is None or isinstance(v, (bool, int)):
        return
    else:
        raise AuditEventError(
            f"payload 里有不能进 JSON 的值 {type(v).__name__}(它在 {path or '<root>'})",
            code="payload_unserializable")


# ── 单 writer 锁(跨进程)────────────────────────────────────────────────────
_guard = threading.Lock()
_thread_locks: dict[str, threading.Lock] = {}
_healthy_roots: set[str] = set()      # 「本进程已经做过一次懒恢复」的书根(B-4)


def _thread_lock_for(root: Path | str) -> threading.Lock:
    key = str(Path(root).resolve())
    with _guard:
        return _thread_locks.setdefault(key, threading.Lock())


def _assert_lock_dir_is_canonical(root: Path | str) -> None:
    """C-2:`writelock._lock_base()` 在锁目录不可写时会**静默退到系统临时目录**。

    对普通写锁那是"宁可少一层保护也别让书变只读";对审计链不成立 —— 两个写者各拿一把
    不同的锁,就是两个 writer,链会真的写坏。所以这里 fail-closed:**只接受
    `<LOOM_HOME>/locks`**,一旦发现退到了临时目录,拒绝追加而不是硬着头皮写。
    (不去改 global `writelock` 的语义:那是全书共用的账,不该被审计链牵着走。)
    """
    try:
        base = lock_path(root, LOCK_KIND).parent.resolve()
        fallback = (Path(tempfile.gettempdir()) / "loom-locks").resolve()
    except OSError:
        raise AuditLockError("算不出事件日志的锁目录,拒绝无保护追加。") from None
    if base == fallback:
        raise AuditLockError(
            f"事件日志的锁目录退到了系统临时目录({base})—— 别的写者可能正用另一把锁,"
            "本次拒绝追加。请检查 LOOM_HOME 是否可写。")


@contextmanager
def _writer_lock(root: Path | str, *, wait: float | None = None):
    """两层:进程内 threading.Lock + OS 文件锁(`writelock.FileLock`,非阻塞轮询到 deadline)。

    轮询而不是阻塞:msvcrt/flock 都没有现成的可中断等待,20ms 一轮对追加足够用。
    `wait=None` 走 `LOCK_WAIT_DEFAULT`(默认值写在函数体里,方便测试把它调短)。
    """
    if wait is None:
        wait = LOCK_WAIT_DEFAULT
    _assert_lock_dir_is_canonical(root)
    tl = _thread_lock_for(root)
    if not tl.acquire(timeout=max(0.0, float(wait))):
        raise AuditLockError("另一线程正持有事件日志写锁。")
    try:
        fl = FileLock(lock_path(root, LOCK_KIND))
        deadline = time.monotonic() + max(0.0, float(wait))
        while True:
            if fl.acquire():
                break
            if getattr(fl, "_degraded", False):
                # 锁文件本身不可用(目录只读等):不能假装有保护,直接失败。
                raise AuditLockError("事件日志写锁文件不可用,拒绝无锁追加。")
            if time.monotonic() >= deadline:
                raise AuditLockError("另一进程正持有事件日志写锁,等超时了(本次事件未写入)。")
            time.sleep(0.02)
        try:
            yield
        finally:
            fl.release()
    finally:
        tl.release()


# ── 写盘 ───────────────────────────────────────────────────────────────────
def _ends_with_newline(path: Path) -> bool:
    try:
        if not path.is_file() or path.stat().st_size == 0:
            return True
        with open(path, "rb") as f:
            f.seek(-1, os.SEEK_END)
            return f.read(1) == b"\n"
    except OSError:
        return True


def _append_bytes(path: Path, data: bytes) -> None:
    """O_APPEND + **单次 os.write** + fsync。半行留给坏行隔离,绝不在这里循环补齐。

    ⚠️ 崩溃可能在半行写到一半时发生(没有收尾换行)。此时直接 append 会把新记录**粘在
    半行尾巴上**,连 recovery 自己也变成坏行 —— 所以先补一个换行把半行截住。
    补换行只是**终止**那一行,不改它任何一个已有字节(原文一字不动的口径仍然成立)。
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    prefix = b"" if _ends_with_newline(path) else b"\n"
    payload = prefix + data
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0)
    fd = os.open(str(path), flags, 0o644)
    try:
        n = os.write(fd, payload)
        os.fsync(fd)                    # 崩溃点在 write 与 fsync 之间=这行丢了,而不是「以为写了」
    finally:
        os.close(fd)
    if n != len(payload):
        # 短写:盘上留下半行(坏行),后续由 recovery 记账。必须报给调用方,不能装作成功。
        raise OSError(f"事件行只写进 {n}/{len(payload)} 字节,盘上会留半行。")


def _encode(rec: dict) -> bytes:
    # allow_nan=False 是最后一道闸:校验层已经挡掉了 NaN/Infinity,这里再兜一次,
    # 保证**盘上永远不会出现** `NaN` 这种只有 Python 认的方言。
    return (json.dumps(rec, ensure_ascii=False, sort_keys=False,
                       separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


def _make_record(seq: int, prev_hash: str, kind: str, payload: dict, actor: str) -> dict:
    rec = {"event_seq": int(seq), "prev_hash": prev_hash, "event_hash": "",
           "created_at": _now(), "kind": kind, "actor": actor, "payload": payload}
    rec["event_hash"] = event_hash_of(rec)
    return {k: rec[k] for k in FIELDS}


# ── 读 ─────────────────────────────────────────────────────────────────────
def _iter_lines(path: Path):
    """逐行产出 (行号, 行内容不含行尾换行)。空行跳过;末尾无换行的半行照样产出(它是坏行)。"""
    if not path.is_file():
        return
    with open(path, "rb") as f:
        for i, raw in enumerate(f, start=1):
            line = raw.rstrip(b"\r\n")
            if not line.strip():
                continue
            yield i, line


def _decode_line(raw: bytes) -> tuple[dict | None, str | None]:
    """一行 -> (记录, None) 或 (None, 稳定原因码)。**只判形状,不判 hash**(hash 另算)。"""
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None, "bad_utf8"
    try:
        obj = json.loads(text)
    except ValueError:
        return None, "bad_json"
    if not isinstance(obj, dict):
        return None, "bad_record"
    if any(k not in obj for k in FIELDS):
        return None, "bad_record"
    seq = obj["event_seq"]
    if not isinstance(seq, int) or isinstance(seq, bool) or seq < 1:
        return None, "bad_record"
    if not _is_hex64(obj["prev_hash"]) or not _is_hex64(obj["event_hash"]):
        return None, "bad_record"
    if not isinstance(obj["kind"], str) or not obj["kind"]:
        return None, "bad_record"
    if not isinstance(obj["actor"], str) or not isinstance(obj["created_at"], str):
        return None, "bad_record"
    if not isinstance(obj["payload"], dict):
        return None, "bad_record"
    return obj, None


_WHY = {
    "bad_utf8": "不是合法 UTF-8",
    "bad_json": "不是合法 JSON(半行 / 被改坏)",
    "bad_record": "字段不全或类型不对",
    "hash_mismatch": "本行 hash 与内容对不上(内容被改过)",
    "prev_hash_mismatch": "prev_hash 与上一条落盘 hash 对不上(链断了)",
    "seq_mismatch": "event_seq 不连续(中间少了或被改了)",
    "genesis_mismatch": "第一条必须 prev_hash=0*64 且 event_seq=1",
}


def _scan(path: Path, *, on_record=None) -> dict:
    """全量走一遍:校验 + 折出末态。**唯一的链走法**:verify / recover / replay 都走这里。

    `trailing` 是 append_event 关心的那一组:它们紧跟在链尾后面,超出它们就没法续链了。
    两类坏行的待遇不同:
    - **结构坏行**(bad_utf8 / bad_json / bad_record,读都读不出来):跳过它继续接链 ——
      插入一条垃圾行不该让后面整段历史失去校验;
    - **内容被改**(hash_mismatch / 接不上前一条):这一行之后每行的 prev_hash 都不可信,
      只做自证,不再要求接续。
    `checked` / `on_record` 只认**完整链校验都过**的那些(内容被改之后的孤立行不计),
    免得把「内容自洽」误读成「历史可信」。**但只给一个 checked 是不够的**:跳过垃圾行
    继续接链这件事必须说出来,否则调用方看到 `checked=7` 会以为 7 条全部可信。所以另返回:
    - `skipped` = 被跳过的结构坏行行号(链从句法上"跨"过了它们);
    - `unverifiable` = 内容被改之后**只能自证、接不上前一条**的记录 [(行号, event_seq)]
      —— 这些行没被证明是伪的,但也没被证明是真的。
    `checked` 只数**业务事件**(kind != "recovery"),记账事件另走 `recovery_events`:
    否则 5 条业务 + 1 条记账会报成 `checked=6`,把"我记了一笔账"混进"我验了六条"。
    """
    out = {"bads": [], "trailing": [], "checked": 0, "recovery_events": 0, "last_seq": 0,
           "last_hash": None, "last_line": 0, "skipped": [], "unverifiable": [],
           "self_ok": 0}
    prev_hash = GENESIS_PREV
    last_seq = 0
    last_hash: str | None = None
    last_line = 0
    broken = False      # 内容被改过之后,后续行只做**自证**,不再要求接上一条
    for line_no, raw in _iter_lines(path):
        obj, code = _decode_line(raw)
        if obj is None:
            out["bads"].append((line_no, raw, code))
            out["skipped"].append(line_no)
            # 结构坏行(读都读不出来)**不**切断链:链是"逐条的 hash 串联",跳过一条垃圾行,
            # 下一条有效记录照样能接上前面那条有效记录。不这样,插一条垃圾行就等于把之后
            # 整段历史判死 —— 测出来的告警会和真实篡改混在一起。
            continue
        if obj["event_hash"] != event_hash_of(obj):
            out["bads"].append((line_no, raw, "hash_mismatch"))
            broken = True       # 内容被改:后面每行的 prev_hash 都不可信了
            continue
        out["self_ok"] += 1     # 自证通过(不管接不接得上) —— replay 用它算"被排除了几条"
        ok, code = True, None
        if not broken:
            if last_hash is None:
                if not (obj["prev_hash"] == GENESIS_PREV and obj["event_seq"] == 1):
                    ok, code = False, "genesis_mismatch"
            elif obj["prev_hash"] != prev_hash:
                ok, code = False, "prev_hash_mismatch"
            elif obj["event_seq"] != last_seq + 1:
                ok, code = False, "seq_mismatch"
        if not ok:
            out["bads"].append((line_no, raw, code))
            broken = True
            continue
        if not broken:
            # 断点之后的孤立行:内容自洽,但不进「完整校验通过」的计数,也不进折叠
            if obj["kind"] == "recovery":
                out["recovery_events"] += 1
            else:
                out["checked"] += 1
            if on_record is not None:
                on_record(obj)
        else:
            # 断过之后收下的行:它自己 hash 对得上,但**没有**被证明接在前一条有效记录上。
            out["unverifiable"].append((line_no, obj["event_seq"]))
        last_seq, last_hash, prev_hash, last_line = (
            obj["event_seq"], obj["event_hash"], obj["event_hash"], line_no)
    # 末条有效记录之后的所有坏行 = 必须记账的那一组
    out["trailing"] = [b for b in out["bads"] if b[0] > last_line]
    out["last_seq"], out["last_hash"] = last_seq, last_hash
    out["last_line"] = last_line
    return out


def _classify_bads(path: Path, bads: list) -> dict:
    """坏行分账 —— **唯一判定**。`recover()` 与 `verify_chain()` 都必须走这里。

    第三轮 P1(R3-3)实测过的矛盾:`recover` 说 `unrecoverable=[2]`,同一时刻 `verify` 说
    `ok=True`。原因是两处各写了一套"算不算已记账"的判断。现在只留这一套:

    一条坏行算"已记账"必须同时满足两条:
      ① 它的 `code` 在可记账白名单里(`_STRUCTURAL_BAD`,即"读都读不出来"的崩溃残留);
      ② 盘上真有哪条 recovery 事件记着**这一行的行号 + 原文 sha256**。
    `hash_mismatch` 一类**内容被改**的行,连记账资格都没有 —— 与有没有 recovery 事件无关。
    """
    done = _recovered_keys(path)
    accountable, unaccountable, recovered, unrecovered = [], [], [], []
    for line_no, raw, code in bads:
        if code not in _STRUCTURAL_BAD:
            unaccountable.append(line_no)        # 内容被改:连记账资格都没有
            unrecovered.append(line_no)
            continue
        accountable.append(line_no)
        if (line_no, _sha256(raw)) in done:
            recovered.append(line_no)
        else:
            unrecovered.append(line_no)
    # `unaccountable` = 无论跑几次 recover 都不会被认账的(篡改);
    # `unrecovered`   = 此刻还没被认账的(含"本可记账但还没记"的崩溃残留)。
    # 前者给 recover() 报账,后者给 verify_chain() 判警 —— 两处用同一份分类,不会打架。
    return {"accountable": accountable, "unaccountable": unaccountable,
            "recovered": recovered, "unrecovered": unrecovered}


def _fast_tip(path: Path) -> dict | None:
    """快路径:只读文件尾一小段,取最后一条完整行。它自证通过就是链尾。

    返回 None ⇒ 交给 `_scan` 全量扫(文件为空 / 尾行是半行 / 尾行坏了 / 单行超窗口)。
    正常追加是 O(1);只有日志已经坏了才走慢路径。
    """
    try:
        size = path.stat().st_size
    except OSError:
        return None
    if size <= 0:
        return None
    with open(path, "rb") as f:
        start = max(0, size - _TAIL_WINDOW)
        f.seek(start)
        blob = f.read()
    if not blob.endswith(b"\n"):
        return None                     # 半行尾巴:得数行号,走全量
    end = len(blob) - 1
    at = blob.rfind(b"\n", 0, end)
    raw = blob[at + 1:end]
    obj, _code = _decode_line(raw)
    if obj is None or obj["event_hash"] != event_hash_of(obj):
        return None
    return obj


def _recovered_keys(path: Path) -> set[tuple[int, str]]:
    """已经记过账的坏行(避免 recover 反复调用时重复写 recovery)。"""
    done: set[tuple[int, str]] = set()
    for line_no, raw in _iter_lines(path):
        obj, _code = _decode_line(raw)
        if obj is None or obj["event_hash"] != event_hash_of(obj):
            continue
        if obj["kind"] != "recovery":
            continue
        p = obj["payload"]
        n, h = p.get("bad_line_no"), p.get("raw_sha256")
        if isinstance(n, int) and isinstance(h, str):
            done.add((n, h))
    return done


def _recovery_record(tip_seq: int, tip_hash: str, line_no: int, raw: bytes, code: str) -> dict:
    """坏行记账。**绝不把坏行原文抄进事件**:它可能是半行、可能是超长行、可能是垃圾字节;
    只留 sha256 供人事后比对(作者手上要是有原件,能证明「就是这一行」)。"""
    return _make_record(tip_seq + 1, tip_hash, "recovery",
                        {"bad_line_no": int(line_no), "raw_sha256": _sha256(raw),
                         "reason": code}, "system")


# ── 对外 API(签名已冻结,下游依赖)──────────────────────────────────────────
def _ensure_recovered_once(root: Path | str) -> None:
    """B-4:每进程每书根**第一次**追加前先做一次懒恢复。

    不做的话 `recover()` 在生产里没有任何调用方 —— 交接件 §4.2-4 承诺的「下次启动能跳过
    并写 RecoveryEvent」就只是一句空话。代价:本进程对该书的**首次**追加会多一次 O(全文)
    扫描(之后由 `_healthy_roots` 短路)。
    0.9.1 的恢复触发点只有两个:**首次审计写入**,或调用方显式 `ensure_healthy`。
    「书本打开时」那个钩子留给审计 UI(0.9.2),现在不假装有。
    """
    key = str(Path(root).resolve())
    with _guard:
        if key in _healthy_roots:
            return
    recover(root)                    # 自带写锁;按 (行号, raw_sha256) 去重,重复跑不会重复记账
    with _guard:
        _healthy_roots.add(key)


def append_event(root: Path | str, kind: str, payload: dict, *, actor: str = "agent") -> dict:
    """在链尾追加一条事件,返回落盘的那条记录(含 event_seq / prev_hash / event_hash)。

    - `kind`:非空字符串(下游按它分派)。**`"recovery"` 是保留名,公开 API 一律拒绝写入**
      (第三轮 P0, R3-1a):recovery 是坏行隔离自己的记账动作,谁都能写就等于谁都能"洗白"
      自己造的坏行。只有 `recover()` / 链尾自动隔离会写它。
    - `payload`:必须能写成**标准 JSON** —— NaN/Infinity、非字符串键、键或值里的孤立代理
      字符、不可序列化的值,一律 `AuditEventError`(**进锁之前**就抛,别让半行落盘)。
    - `actor`:非空字符串,同样在进锁前校验(自填字符串不是身份,但至少要是个字符串,
      不能悄悄落成一条坏行)。
    - 单行上限 `MAX_EVENT_BYTES`(64 KiB,含换行):超了抛 `AuditEventError(code="event_too_large")`。
      不设上限的后果是「一条超长事件 ⇒ 之后每次追加都退化成全文扫描」,而且会连带
      让 `_fast_tip` 永远读不到链尾。
    - 锁内做「读链尾 → 算 hash → 单次 write → fsync」,所以并发追加不会算出同一个 seq。
    - 链尾是坏的(半行 / 坏行)⇒ 先把它们记成 `recovery` 事件,再追加本条。**原文一个字节
      都不动** —— recovery 是追加,不是修复。
    - ⚠️ 快路径信任「最后一条有效记录就是链尾」(正常追加下它必然就是,seq 单调递增)。若有人
      手工**重排/改号**让链尾不是最大 seq,新事件可能撞号 —— 那属于篡改用例,由
      `verify_chain` 报 `seq_mismatch`,本条不做全文扫描来兜它(否则每次追加都是 O(全文))。
    """
    if not isinstance(kind, str) or not kind.strip():
        raise AuditEventError("事件的 kind 得是非空字符串。", code="bad_kind")
    if kind.strip() == "recovery":
        # R3-1a:公开 API 不写记账事件。否则攻击者一条 append 就能把 tampered 洗成 recovered
        # (第三轮实测:改坏第 2 行 -> 伪造 recovery{bad_line_no:2, raw_sha256:…, reason:"bad_json"})
        # R4B-4:`kind.strip()` 而不是精确串 —— "recovery " / " recovery" / "recovery\0"
        # 落盘也洗不白(`ok` 只认 clean),但人或下游拿 `kind.strip()=="recovery"` 一读就会
        # 误认成记账事件,不如直接拒。**大小写不扩**(`RECOVERY` 照旧放行)。
        raise AuditEventError(
            "kind=\"recovery\" 是保留名,只能用 recover() 写,公开 API 不受理。",
            code="reserved_kind")
    _check_text(kind, "kind")
    _check_text(actor, "actor")
    _check_payload(payload)          # 早失败:NaN / 非字符串键 / 孤立代理字符都在这里挡掉

    _ensure_recovered_once(root)     # 本进程首次追加前先结清旧账(B-4)
    path = events_path(root)
    with _writer_lock(root):
        tip_seq, tip_hash = 0, GENESIS_PREV
        tip = _fast_tip(path)
        if tip is not None:
            tip_seq, tip_hash = tip["event_seq"], tip["event_hash"]
        elif path.is_file() and path.stat().st_size:
            scan = _scan(path)
            tip_seq, tip_hash = scan["last_seq"], (scan["last_hash"] or GENESIS_PREV)
            for line_no, raw, code in scan["trailing"]:
                rec = _recovery_record(tip_seq, tip_hash, line_no, raw, code)
                _append_bytes(path, _encode(rec))
                tip_seq, tip_hash = rec["event_seq"], rec["event_hash"]
        rec = _make_record(tip_seq + 1, tip_hash, kind, payload, actor)
        data = _encode(rec)
        if len(data) > MAX_EVENT_BYTES:
            # 精确大小要算上本条自己的 seq/hash 长度,所以这里再兜一次(体积判断不花 I/O)。
            raise AuditEventError(
                f"这条事件 {len(data)} 字节,超过单行上限 {MAX_EVENT_BYTES}。"
                "超长事件会让之后每次追加都退化成全文扫描:请把大块内容放到别处、"
                "事件里只留引用(路径 + sha256)。",
                code="event_too_large")
        _append_bytes(path, data)
        return rec


def read_events(root: Path | str) -> list[dict]:
    """**只解析,不验链。** 逐行读,坏行跳过,自证 hash 对不上的行也跳过(不抛、不改文件)。

    ⚠️ 这个函数**不是**可信来源(R3-2):它不检查 `prev_hash` 是否连得上,所以手工插入一条
    `event_seq=99` 且自证合法的行,它照样会把那条交给你。要判"这条历史可不可信"用
    `verify_chain()`;要拿派生状态用 `replay()`(那个只折连续段)。
    """
    out: list[dict] = []
    for _line_no, raw in _iter_lines(events_path(root)):
        obj, code = _decode_line(raw)
        if obj is not None and code is None and obj["event_hash"] == event_hash_of(obj):
            out.append(obj)
    return out


def verify_chain(root: Path | str) -> dict:
    """只读校验整条链。**不改文件、不写 recovery**(那是 `recover` 的事)。

    返回 {"ok", "status", "checked", "first_bad_seq", "reason", ...}:

    **三态 `status` + `ok` 的新语义(第三轮 P0 裁定,2026-12-11)**:
    | status | ok | 含义 |
    |---|---|---|
    | `clean` | **True** | 一行坏行都没有 |
    | `recovered` | **False** | 有坏行且已记账(**但记账不可信**) |
    | `tampered` | **False** | 有坏行且未记账 |

    **`recovered` 不表示「恢复正常」,表示「链里有已知损坏,需要人来判断」**(名字不好但
    临近冻结不改,改动面太大)。

    **`ok=True` 只允许 `clean`。有任何坏行,不论记没记账,一律 `ok=False`。**
    为什么改了:原来 `recovered ⇒ ok=True`,可"已记账"本身只是链内的一条事件 ——
    攻击者**不需要调 `recover()`、不需要碰内部函数**,用公开 API 写一条 recovery 就把
    `tampered` 洗成了 `recovered`,而 `reason` 可以撒谎、`actor` 是自填字符串。
    既然"已记账"没有任何链外凭据,它就没有资格让 `ok` 变真:时守不住的东西不要写进返回值。
    `ok` 只回答"这条链干净吗",不回答"我认得这条坏行吗" —— 那是 `status` + `recovered_lines`
    的活,给人看,不给程序当闸。

    ⚠️ **在 S6–S8 把 recovery 纳入 Merkle + 锚点覆盖之前,`status=recovered` 不得被当作
    可信状态**:它只表示"有一条已知损坏,请人来看"。

    其余字段:
    - `checked` = **完整链校验都通过**的**业务事件**条数(记账事件单列 `recovery_events`;
      内容被改之后的孤立行再自洽也不计);
    - `first_bad_seq` = 首个**未记账**坏行处**本应**的 event_seq(坏行本身没有可信 seq);
      `first_bad_line` = 它的物理行号;`reason` = 给人看的那句话;
    - `bad_lines` = 全部坏行行号;`recovered_lines` / `unrecovered_lines` = 按是否已记账劈开;
    - `skipped_lines` = 被跳过的结构坏行(链从句法上"跨"过了它们,连接仍验过);
    - `unverifiable_links` = `[{"line","event_seq"}]` —— 内容被改之后只能自证、**接不上前一条**
      的记录;
    - `last_seq` / `last_event_hash` = 链尾,**给外部锚点(S7 回执)拿去比对的接口**。

    **三者关系一句话**(R4B-1 修正:等价式中间那一环原来是错的):
    ```
    ok=True  ⇔  status=clean  ⇔  bad_lines == []
    bad_lines == []  ⟹  skipped_lines 与 unverifiable_links 都为空      （只有这一方向）
    ```
    ⚠️ **反方向不成立**:`bad_lines` 非空而两个风险键都空是正常形状 —— 比如**末行内容被改**,
    结果是 `ok=False / status=tampered / skipped=[] / unverifiable=[]`(它后面没有行了,
    所以没有"接不上的连接"可报)。**照"两键都空即可信"去实现调用方,会把末行被改判成可信。**

    ⚠️ **无外部锚点时,有三类篡改不可检出**(固有边界,不是缺陷,不许在这里假装能修):
    1. **尾部删除** —— 删掉最后 N 条,剩下的前缀完全自洽;N=全部(删掉整个 `events.jsonl`)时
       得到 `ok=True / clean / checked=0`,而**「空文件」与「本来就是空的书」在字节层面不可区分**,
       要分开只能靠外部锚点知道"本来应该有多少条";
    2. **整链重算** —— 连 `prev_hash` 一起重算,链内自洽(Merkle + STH 才治它,S6);
    3. **正确接链的伪造追加** —— 用正常的 `append_event` 追加一条伪造的业务事件,它自己就是
       合法的一节,链内校验**完全合法**,检不出 —— 这是"事件内容本身可不可信"的问题,
       不是链能回答的问题。

    ⚠️ **无外部锚点时,尾部删除不可检出**:删掉最后 N 条,剩下的前缀完全自洽,§链内校验
    看不出任何痕迹。**N = 全部**时连文件都不存在了,于是"空文件"与"本来就是空的书"在字节
    层面不可区分 —— 要分开只能靠外部锚点知道"本来应该有多少条"。
    另外两类同样检不出(见上文三类边界):整链重算、以及用正常 `append_event` 追加的伪造事件。
    `last_seq` / `last_event_hash` 是留给外部锚点(S7 回执 / 作者离线留档)的接口。**不许假装能修。**

    纯空白行被容忍(不算坏行);末尾没有换行的半行算坏行。
    """
    path = events_path(root)
    empty = {"ok": True, "status": STATUS_CLEAN, "checked": 0, "recovery_events": 0,
             "first_bad_seq": None, "reason": None, "first_bad_line": None,
             "bad_lines": [], "recovered_lines": [], "unrecovered_lines": [],
             "skipped_lines": [], "unverifiable_links": [],
             "last_seq": 0, "last_event_hash": None}
    if not path.is_file():
        return empty
    scan = _scan(path)
    bads = scan["bads"]
    cls = _classify_bads(path, bads)
    recovered_lines, unrecovered = cls["recovered"], cls["unrecovered"]
    first = next((b for b in bads if b[0] in set(unrecovered)), None)
    if not bads:
        status = STATUS_CLEAN
    elif unrecovered:
        status = STATUS_TAMPERED
    else:
        status = STATUS_RECOVERED
    if first is not None:
        reason = f"第 {first[0]} 行:{_WHY.get(first[2], first[2])}[{first[2]}]"
    elif recovered_lines:
        reason = (f"第 {'、'.join(map(str, recovered_lines))} 行是已记账的坏行"
                  "(recovery 事件已在链尾登记);记账只是「我认账」,不是「它是好的」——"
                  "S6–S8 把它纳入锚点之前,不要把 recovered 当可信状态。")
    else:
        reason = None
    return {
        "ok": status == STATUS_CLEAN,       # 只有干净才 ok
        "status": status,
        "checked": scan["checked"],
        "recovery_events": scan["recovery_events"],
        "first_bad_seq": _expected_seq_before(path, first[0]) if first else None,
        "reason": reason,
        "first_bad_line": first[0] if first else None,
        "bad_lines": [b[0] for b in bads],
        "recovered_lines": recovered_lines,
        "unrecovered_lines": unrecovered,
        "skipped_lines": list(scan["skipped"]),
        "unverifiable_links": [{"line": ln, "event_seq": seq}
                               for ln, seq in scan["unverifiable"]],
        "last_seq": scan["last_seq"],
        "last_event_hash": scan["last_hash"],
    }


def ensure_healthy(root: Path | str) -> dict:
    """B-4:生产侧的唯一入口 —— 先结清旧账(recover),再报状态(verify)。

    0.9.1 的触发点只有两个:`append_event` 的**每进程首次**懒恢复,以及调用方显式调本函数。
    「书本打开时自动跑」要等审计 UI(0.9.2),现在没有那个钩子,别在文档里假装有。
    返回 = `verify_chain()` 的全部字段 + `appended`(本次新记了几条 recovery)。
    """
    rep = recover(root)
    out = verify_chain(root)
    out["appended"] = rep["appended"]
    return out



def _expected_seq_before(path: Path, line_no: int) -> int:
    """坏行处「本应」的 seq = 它前面最近一条有效记录的 seq + 1(前面一条都没有就是 1)。"""
    prev = 0
    for ln, raw in _iter_lines(path):
        if ln >= line_no:
            break
        obj, code = _decode_line(raw)
        if obj is not None and code is None and obj["event_hash"] == event_hash_of(obj):
            prev = obj["event_seq"]
    return prev + 1


def replay(root: Path | str) -> dict:
    """把事件折叠成派生状态。**它不是第二真相** —— 删了随时能从事件重算。

    返回 {"events", "replayed_last_seq", "last_seq", "last_event_hash", "by_kind",
          "by_actor", "latest_by_kind", "first_at", "last_at", "bad_lines", "unverified",
          "recovery_events"}。

    **只折「自证通过 且 链连续」的段(第三轮 P1, R3-2)**:之前的版本只验自证,于是
    手工伪造一行 `event_seq=99` 就能把 `last_seq` 顶到 99、把 `attacker` 塞进 `by_actor`,
    业务读数被污染。现在走与 `verify_chain` **同一个** `_scan`(R3-3 的"共用一套判定"),
    断点之后只能自证的行一律**不折**,并按条数记进 `unverified`。

    `events` / `by_kind` / `by_actor` 等只含通过完整链校验的**业务事件**(与 `verify_chain`
    的 `checked` 同口径),记账事件单列 `recovery_events`;`replayed_last_seq` 是被折进去的
    最后一条(含记账)的 seq,`last_seq` 是盘上链尾的 seq —— 两者不等就说明盘子中间断过。
    """
    fold = {"events": 0, "replayed_last_seq": 0, "last_seq": 0, "last_event_hash": None,
            "by_kind": {}, "by_actor": {}, "latest_by_kind": {}, "recovery_events": 0,
            "first_at": None, "last_at": None, "bad_lines": [], "unverified": 0}
    path = events_path(root)
    if not path.is_file():
        return fold

    def _fold(obj: dict) -> None:
        fold["replayed_last_seq"] = obj["event_seq"]
        fold["last_event_hash"] = obj["event_hash"]
        at = obj["created_at"]
        if fold["first_at"] is None or at < fold["first_at"]:
            fold["first_at"] = at
        if fold["last_at"] is None or at > fold["last_at"]:
            fold["last_at"] = at
        if obj["kind"] == "recovery":
            # R4B-3:`events` / `by_kind` / `by_actor` 只含**业务事件**,与 verify 的 `checked`
            # 口径对齐。以前 events 把记账事件也数了(实测 6 = 5+1),于是一个只写过 5 条业务
            # 事件的书会被读成"6 条"。
            fold["recovery_events"] += 1
            return
        fold["events"] += 1
        fold["by_kind"][obj["kind"]] = fold["by_kind"].get(obj["kind"], 0) + 1
        fold["by_actor"][obj["actor"]] = fold["by_actor"].get(obj["actor"], 0) + 1
        fold["latest_by_kind"][obj["kind"]] = obj["event_seq"]

    scan = _scan(path, on_record=_fold)
    fold["last_seq"] = scan["last_seq"]
    fold["bad_lines"] = [b[0] for b in scan["bads"]]
    # 被排除的条数 = 自证通过但没折进去的(含"接不上前一条"和"连 prev_hash 都对不上"两种)
    fold["unverified"] = max(0, scan["self_ok"] - fold["events"])
    fold["by_kind"] = dict(sorted(fold["by_kind"].items()))
    fold["by_actor"] = dict(sorted(fold["by_actor"].items()))
    return fold


def recover(root: Path | str) -> dict:
    """启动时扫一遍:**只追加** recovery 事件给每个还没记过账的**结构坏行**,原文一字不动。

    ⚠️ **只记「读都读不出来」的行**(bad_utf8 / bad_json / bad_record —— 崩溃残留的形状),
    绝不记「内容被改」的行(hash_mismatch / 接不上前一条)。篡改只能由人来处理,代码不许
    自己赦免。**判定与 `verify_chain` 共用 `_classify_bads()`**(第三轮 P1, R3-3:两套判定
    会打架 —— 实测出现过 ``recover`` 说 `unrecoverable=[2]` 而同一时刻 ``verify`` 说 `ok=True``)。

    ⚠️ 即使这里认了账,`verify_chain` 也**不会**因此返回 `ok=True`(第三轮 P0):记账只是
    "我认账",不是"它是好的"。recovery 事件自己也是链内的一条,**没有链外凭据**,
    所以它不能充当可信状态。

    与 `append_event` 的分工:`append_event` 只处理链尾那一小段(不然每次追加都要 O(全文));
    中间行的坏账攒到下一次启动由这里统一记账。同一个坏行重复调用不会重复记账
    (按 (行号, raw_sha256) 去重)。
    返回 {"checked", "bad_lines", "appended", "unrecoverable"}:
    `bad_lines` = 有记账资格的结构坏行(含已记过的);`unrecoverable` = 拒绝记账的篡改行。
    """
    path = events_path(root)
    if not path.is_file():
        return {"checked": 0, "bad_lines": [], "appended": 0, "unrecoverable": []}
    with _writer_lock(root):
        scan = _scan(path)
        cls = _classify_bads(path, scan["bads"])
        tip_seq, tip_hash = scan["last_seq"], (scan["last_hash"] or GENESIS_PREV)
        appended = 0
        by_line = {b[0]: b for b in scan["bads"]}
        for line_no in cls["accountable"]:
            _ln, raw, code = by_line[line_no]
            if line_no in cls["recovered"]:
                continue                      # 已记过账(去重靠 _classify_bads 的同一套判据)
            rec = _recovery_record(tip_seq, tip_hash, line_no, raw, code)
            _append_bytes(path, _encode(rec))
            tip_seq, tip_hash = rec["event_seq"], rec["event_hash"]
            appended += 1
        return {"checked": scan["checked"],
                "bad_lines": cls["accountable"],
                "appended": appended,
                "unrecoverable": cls["unaccountable"]}
