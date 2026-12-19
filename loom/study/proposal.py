# -*- coding: utf-8 -*-
"""书房 · 候选卡确认（0.9.0-beta G-3c）：作者在卡上点「落库」时走这里。

**为什么书房不能复用 `usecases.partner_confirm`**：两者的**根不同**。

| 东西 | 根 |
|---|---|
| 书（领航员/智库的卡） | 各书的项目根 |
| 书房（知识顾问的卡） | `libroot.library_root()`（知识库根） |

书根那套确认链会去解析「设定集槽位 / 新建项 / 章节」，在这张卡上全是错的落点；
而书房只认 `教材/`、`素材/` 两层，外加 `知识顾问初稿/`（2026-11-17 为「修初稿」开的第三格）。
所以这里是一条独立的、**只有三个落点**的确认链。

第三格为什么也归这条链、而不是让工具直接写盘（作者 2026-11-17 拍板 C 案）：初稿是模型
自己的草稿，改一份**已经存在**的文件正是最该由作者点头的动作——工具只出卡，作者在卡上
点「落库」才落。落盘那一步会先把盘上现存的那一份留个副本到 `乱码原件/`（只增不减），
所以"修复"不会把任何证据丢掉。

**三条纪律**（每条都对应一次踩坑或一条裁定）
1. 落点必须在 `教材/`、`素材/` 或 `知识顾问初稿/` 之下，且归一化后不得跳出去（`..`、盘符、绝对路径一律拒）；
2. 拿锁用 `usecases.try_lock(知识库根, timeout=3.0)`——与书根 F 项同一个变体：
   连续点两张卡时第二张等 3 秒吸收前一张的尾巴；真拿不到就 409 `library_busy`（**不是**"过期"）；
3. 找不着卡只说"这张卡不在了"，**文案里不许出现「已过期」**（0.8.13 踩过的用词禁令）。

**教材的写盘口径**：卡上的 `content` 就是这一册的正文（概要），前置一小段 front-matter
写 `状态: 概要待扩写`。**同名册已存在且不是我们自己的概要**时**不覆盖**——那是作者手写的教材，
静默盖掉等于删稿。这种情况回 409 `slot_exists`，让作者换个册名（按钮保留可重试）。
"""
from __future__ import annotations

import re
import time
from pathlib import Path

from .library import library_root
from .. import partner_store

# 教材册的 front-matter 标记：只有带这个标记的文件才允许被下一次落卡覆盖
_DRAFT_MARK = "状态: 概要待扩写"
# 三个落点（2026-11-17 加第三格）：教材/素材 是 `<类别>/<科目>/<名字>.md` 三级；
# 知识顾问初稿 是 `<类别>/<BV> <标题>.md` 两级（它没有"科目"这一层）。
_CATEGORIES = ("教材/", "素材/", "知识顾问初稿/")
# 各落点要求的最少段数（含类别那一段）
_MIN_SEGMENTS = {"教材/": 3, "素材/": 3, "知识顾问初稿/": 2}
# 段数**恰好等于**的类别（0.9.0-beta P8：初稿只有 `<类别>/<BV> <标题>.md` 两级）。
# 只写下限时 `知识顾问初稿/a/b/c.md`（4 段）也能过，会落进一个本不存在的子目录；
# 教材/素材那边保持"≥3"不变——它们的科目层本来就是开着的。
_EXACT_SEGMENTS = {"知识顾问初稿/": 2}
# 初稿落库时乱码原件的归档子目录（只增不减）。
_ORIG_SUBDIR = "乱码原件"


def _err(code: str, message: str) -> dict:
    return {"ok": False, "code": code, "message": message}


def _cards_root() -> Path:
    return library_root()


def normalize_slot(slot: str) -> tuple[str, str] | None:
    """把作者/卡上的落点归一成 `(相对路径, 类别)`；不合规返回 None。

    - 反斜杠一律当分隔符；去掉 `.` 段；
    - 必须在 `教材/`、`素材/` 或 `知识顾问初稿/` 之下（补前缀不做——那是出卡时的宽松，确认时必须严）；
    - 拒绝对路径、盘符、`..`、空段不足该类别的段数下限
      （教材/素材 必须 `<类别>/<科目>/<名字>.md`；初稿 只有 `<类别>/<BV> <标题>.md` 两级）。
    """
    raw = str(slot or "").strip().replace("\\", "/")
    if not raw or (len(raw) >= 2 and raw[1] == ":"):     # 盘符判定只看串首（`C:/…`）
        return None
    if raw.startswith("/") or raw.startswith("//"):
        return None
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        return None
    rel = "/".join(parts)
    if not rel.endswith(".md"):
        rel = rel + ".md"
    kind = next((c for c in _CATEGORIES if rel.startswith(c)), None)
    if kind is None:
        return None
    segs = len(rel.split("/"))
    if segs < _MIN_SEGMENTS.get(kind, 3):
        return None
    exact = _EXACT_SEGMENTS.get(kind)
    if exact is not None and segs > exact:
        return None
    # 归档子目录不是落点（0.9.0-beta P8 实测：卡上 slot 指进 `乱码原件/` 会改写归档副本，
    # 原件文字当场消失）。这一段是"证据仓库"，任何类别都不许往里写。
    if parts[0] == kind.rstrip("/") and len(parts) > 2 and parts[1] == _ORIG_SUBDIR:
        return None
    return rel, kind.rstrip("/")


def _inside(root: Path, rel: str, kind: str = "") -> Path | None:
    """`rel` 落到 root 里面**且首段确实是它声称的那个类别**才给绝对路径；否则 None。

    两道保险叠用：
    1. `resolve()+relative_to` —— 挡 `..` 与指向根外的 junction/符号链接；
    2. **resolve 之后再核首段**（核心运行只读复核 P2-1 指出的）：根内完全可以有一个
       `教材/in → 素材/心理` 的 junction，第 1 道放行、`kind` 仍报"教材"，而真实落点在素材下。
       不越根，但"只有 `教材/` 与 `素材/` 两个落点"这条口径就被符号链接改写了。
    """
    target = (root / rel).resolve()
    try:
        relp = target.relative_to(root.resolve())
    except ValueError:
        return None
    if kind:
        first = relp.parts[0] if relp.parts else ""
        if first != kind:
            return None
    return target


def _write_volume(target: Path, body: str) -> dict:
    """教材：新建，或覆盖**我们自己**上一步写的概要（带 `_DRAFT_MARK`）。"""
    if target.exists():
        try:
            old = target.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return _err("write_failed", f"读不了现有那一册：{exc}")
        if _DRAFT_MARK not in old[:400]:
            return _err("slot_exists",
                        f"《{target.stem}》已经有一份不是概要的正文，没有覆盖它。"
                        "换个册名再落（按钮可以再点一次）。")
    stamp = time.strftime("%Y-%m-%dT%H:%M")
    head = f"---\n{_DRAFT_MARK}\n生成: {stamp}\n来源: 书房候选卡\n---\n\n"
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(head + body.strip() + "\n", encoding="utf-8")
    except OSError as exc:
        return _err("write_failed", f"写不进教材目录：{exc}")
    return {"ok": True, "path": str(target)}


def _write_material(rel: str, body: str) -> dict:
    """素材：走既有管线 `material.save_note`（纯写盘、零模型调用、重名不覆盖）。"""
    from . import material
    parts = rel.split("/")
    subject = parts[1] if len(parts) > 1 else material.DEFAULT_SUBJECT
    title = Path(rel).stem
    saved = material.save_note(title, subject, body)
    if not saved.get("ok"):
        return _err("write_failed", str(saved.get("reason") or "没写进去。"))
    return {"ok": True, "path": str(saved["路径"])}


def _free_copy_path(keep_dir: Path, stem: str, stamp: str) -> Path:
    """副本落点：同秒撞名就加 `-2`/`-3`……**保证永不重名**（0.9.0-beta P8）。

    为什么要它（T2 只读复核实测出来的 P1）：
    时间戳只到秒。同一秒里两张不同卡落同一格，第二张的原件副本会**盖掉**第一张，
    `乱码原件/` 里只剩 1 份——丢掉的正是"修复不丢证据"要保的那份。
    这里改的是"挑一个空位"，而不是"允许覆盖已有副本"。
    """
    base = keep_dir / f"{stem}.{stamp}.md"
    if not base.exists():
        return base
    n = 2
    while True:
        cand = keep_dir / f"{stem}.{stamp}-{n}.md"
        if not cand.exists():
            return cand
        n += 1


def _write_draft(target: Path, body: str) -> dict:
    """初稿：写同一条视频的初稿（覆盖同名那份，**但先留副本**）。

    「修初稿」的卡上带的是重出的干净正文，而盘上现存的那一份才是被乱码毁掉的原件。
    所以这里**先读盘上那一份、留个副本到 `知识顾问初稿/乱码原件/`**，再写新的——
    副本只增不减（带时间戳 + 撞名后缀，永不重名），正文才覆盖。谁都没被删掉。

    三道保险：
    1. 目标必须是初稿（`标签: 初稿`）或**尚不存在**；别的东西一律不覆盖
       （作者手写的 md 落在这一层也不是不可能，静默盖掉等于删稿）；
    2. 副本读不出来就**不写**——宁可这次落库失败，也不让"修复"变成一个删掉原件的动作；
    3. **`乱码原件/` 不是落点**：它是证据仓库。`normalize_slot` 已经拦住了正常路径，
       这里再核一次 `parent.name`，挡住"绕过归一化直接调进来"的内部调用。
    """
    from . import draft as _d

    if target.parent.name == _ORIG_SUBDIR:
        return _err("slot_out_of_scope",
                    f"「{_ORIG_SUBDIR}」是放原件副本的归档目录，不是落点；初稿请落在 "
                    f"「知识顾问初稿/<BV> <标题>.md」。")

    old = ""
    if target.exists():
        try:
            old = target.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            return _err("write_failed", f"读不了现有那份初稿：{exc}")
        meta = _d.meta_of(target)
        if meta.get("标签") != _d.TAG:
            return _err("slot_exists",
                        f"「{target.name}」已经有一份不是初稿的东西，没有动它。"
                        "换个名字再落（按钮可以再点一次）。")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if old.strip():
        keep_dir = target.parent / _ORIG_SUBDIR
        keep = _free_copy_path(keep_dir, target.stem, stamp)
        try:
            keep_dir.mkdir(parents=True, exist_ok=True)
            keep.write_text(old, encoding="utf-8")
        except OSError as exc:
            return _err("write_failed", f"原件副本没留成，所以这次没写：{exc}")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body if body.endswith("\n") else body + "\n", encoding="utf-8")
    except OSError as exc:
        return _err("write_failed", f"写不进初稿目录：{exc}")
    return {"ok": True, "path": str(target)}


def _append_confirm(root: Path, card: dict, pid: str, rel: str, path: str) -> dict:
    """确认事件追加到 `知识库/.伙伴对话/agent-<角色>.jsonl`（带 `via:"书房"`）。

    这一步是「待拍板角标」与 `find_proposal` 的唯一依据：卡落库了、事件没落，
    作者就会在角标里看到一张已经落过的卡。
    """
    from .. import agent_chat
    from ..collab import _ALL_ROLES

    role = str(card.get("角色") or "").strip()
    if role not in _ALL_ROLES:
        role = "知识顾问"
    ev = {"t": "confirm", "id": pid, "slot": rel, "path": path,
          "via": "书房", "ts": time.strftime("%Y%m%d-%H%M%S")}
    # 会话号一律写出来（核心运行复核 P2-3）：书房其它事件都带它，confirm 若缺，
    # 按 `via+conversation_id` 过滤的历史回读里这条 confirm 就会被漏掉——卡会一直显示"待落库"。
    ev["conversation_id"] = str(card.get("conversation_id") or "默认")
    try:
        agent_chat._append_event(root, role, ev)
    except OSError as exc:      # noqa: F841 - 事件落不下不影响这次落库结果，但要报出来
        return {"ok": True, "path": path, "event": {}, "warning": f"确认事件没记上：{exc}"}
    return {"ok": True, "path": path, "event": ev}


def _already_confirmed(root: Path, pid: str) -> dict | None:
    """这张卡是不是**已经落过**了。落过就返回那条 confirm 事件（含 path）。

    为什么要查（核心运行复核 P2-4 实测）：素材落盘走 `save_note`，它是"重名加后缀、绝不覆盖"，
    所以同一张卡点两次会生成 `笔记(2).md` 并再记一条 confirm。前端成功后会把按钮禁掉，
    但**历史回放重渲染出来的卡**再点一次就会真的重复落。教材那边靠 `_DRAFT_MARK` 天然幂等，
    素材这边只能靠这条查重。
    """
    try:
        evs = partner_store.all_events(root)
    except Exception:      # noqa: BLE001 - 查不了就当没落过（宁可多落一份，也别把好的卡判成已落）
        return None
    for ev in reversed(evs):
        if ev.get("t") == "confirm" and ev.get("id") == pid:
            return ev
    return None


def confirm(proposal_id: str, *, content: str = "", slot: str = "") -> dict:
    """确认一张书房候选卡。返回 `{ok, path, kind, event}` 或 `{ok:False, code, message}`。

    这个函数**不向外抛**：所有失败都收敛成 `code`，因为每一种失败对作者的意义不同
    （卡没了 / 落点越界 / 知识库忙 / 写不进去）。写盘那一段整体套了 try——
    盘上会不会抛不全由我们说了算（`save_note` 带着 `@tool_commit`，在带票据的上下文里
    `StaleRequest` 会从那里逃出来；那样作者会拿到 500 而不是契约里的 `write_failed`）。
    """
    root = _cards_root()
    pid = str(proposal_id or "").strip()
    if not pid:
        return _err("proposal_gone", "没有提案号，落不了库（可能页面已经刷新过）。")
    card = partner_store.find_proposal(root, pid)
    if card is None:
        return _err("proposal_gone", "这张卡不在了（可能已归档或已删除）。")

    got = normalize_slot(slot or str(card.get("slot") or ""))
    if got is None:
        # 归档目录单独说一句（0.9.0-beta P8）：它是证据仓库，被当成落点写过一次，
        # 归档副本当场被改写。笼统的"越界"会让作者以为是路径写错，不知道怎么改。
        raw_slot = str(slot or card.get("slot") or "")
        if _ORIG_SUBDIR in raw_slot.replace("\\", "/").split("/"):
            return _err("slot_out_of_scope",
                        f"「{_ORIG_SUBDIR}」是放原件副本的归档目录，不是落点；"
                        "初稿请落在「知识顾问初稿/<BV> <标题>.md」。")
        return _err("slot_out_of_scope",
                    f"书房只能落「教材/」「素材/」或「知识顾问初稿/<BV> <标题>.md」，"
                    f"这张卡的落点是 {raw_slot or '（空）' }。")
    rel, kind = got
    body = (str(content or "").strip() or str(card.get("content") or "").strip())
    if not body:
        return _err("write_failed", "这张卡上没有正文，落不了库。")
    target = _inside(root, rel, kind)
    if target is None:
        return _err("slot_out_of_scope",
                    f"落点不在「{kind}/」之下（或越出了知识库）：{rel}")

    # 已经落过就直接回既有路径（素材的落盘器是"重名加后缀"，不查重就会落出第二份）
    done = _already_confirmed(root, pid)
    if done is not None:
        return {"ok": True, "path": str(done.get("path") or ""), "kind": kind,
                "event": done, "已确认": True}

    from .. import usecases
    lock = usecases.try_lock(root, timeout=3.0)
    if lock is None:
        return _err("library_busy", "知识库正在写别的册，等它写完再点。")
    try:
        try:
            if kind == "教材":
                written = _write_volume(target, body)
            elif kind == "知识顾问初稿":
                written = _write_draft(target, body)
            else:
                written = _write_material(rel, body)
        except Exception as exc:      # noqa: BLE001 - 盘上抛什么都收敛成契约里的 write_failed
            written = _err("write_failed", f"{type(exc).__name__}: {exc}")
    finally:
        try:
            lock.release()
        except Exception:      # noqa: BLE001 - 放不掉也不能把落库结果吞掉
            pass
    if not written.get("ok"):
        return written
    out = _append_confirm(root, card, pid, rel, written["path"])
    out["kind"] = kind
    return out
