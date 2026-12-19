"use strict";

/* P9（J 项，2026-11-17）：占用页。
 *
 * 后端契约（需求方钉死，字段名照抄）：
 *   GET  /api/space → 200 {"ok":true,"总占用":<int>,"文件数":<int>,"扫描毫秒":<int>,
 *        "项":[{"key","名称","路径","大小","文件数","最后使用","级别","说明","可清"}]}
 *   POST /api/space/clean {"key","confirm":bool}
 *        200 {"ok":true,"清掉字节":<int>,"清掉文件数":<int>,"剩字节":<int>,"跳过":[…]}
 *        200/409 {"ok":false,"code":"needs_confirm"|"forbidden"|"unknown_item","message":"人话"}
 *
 * 口径：级别文案照后端原样显示，只按级别上色（可直接清=绿 / 要确认=黄 / 不许动=灰）；
 * 清理一律由作者点；不许动那行不给按钮。常用 1–3 秒出表；目录大时会慢，3 秒还没回来
 * 就换中期文案、最多等 60 秒（2026-12-11 F4：不再 20 秒一刀切），期间不白屏。
 */
window.StudySpace = (() => {
  const { makeNode, safeFetch, heading, toast } = window.StudyCore;
  let seq = 0;

  const LEVEL_CLASS = { "可直接清": "ok", "要确认": "warn", "不许动": "forbid" };

  function fmtBytes(n) {
    n = Number(n);
    if (!Number.isFinite(n) || n < 0) return "—";
    if (n < 1024) return n + " B";
    const units = ["KB", "MB", "GB", "TB"];
    let v = n / 1024, i = 0;
    while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
    return v.toFixed(1) + " " + units[i];
  }

  function relTime(iso) {
    const t = Date.parse(String(iso || ""));
    if (!Number.isFinite(t)) return "—";
    const diff = Math.max(0, Date.now() - t);
    const MIN = 60000, HOUR = 60 * MIN, DAY = 24 * HOUR;
    if (diff < MIN) return "刚刚";
    if (diff < HOUR) return Math.floor(diff / MIN) + " 分钟前";
    if (diff < DAY) return Math.floor(diff / HOUR) + " 小时前";
    if (diff < 30 * DAY) return Math.floor(diff / DAY) + " 天前";
    if (diff < 365 * DAY) return Math.floor(diff / (30 * DAY)) + " 个月前";
    return Math.floor(diff / (365 * DAY)) + " 年前";
  }

  function absTime(iso) {
    const t = Date.parse(String(iso || ""));
    return Number.isFinite(t) ? new Date(t).toLocaleString("zh-CN", { hour12: false }) : "";
  }

  /* 一行 = 一个「项」。操作列按级别给按钮或说明；清理结果就近显示在这一行的结果行里。 */
  function spaceRow(item) {
    const tr = makeNode("tr", "space-row");
    const level = String(item["级别"] || "");
    const cls = LEVEL_CLASS[level] || "forbid";

    tr.appendChild(makeNode("td", "space-name", String(item["名称"] || item.key || "")));
    const pathCell = makeNode("td", "space-path", String(item["路径"] || ""));
    pathCell.title = String(item["路径"] || "");
    tr.appendChild(pathCell);
    tr.appendChild(makeNode("td", "space-size", fmtBytes(item["大小"])));
    tr.appendChild(makeNode("td", "space-count", String(item["文件数"] == null ? "—" : item["文件数"])));
    const lastCell = makeNode("td", "space-last", relTime(item["最后使用"]));
    lastCell.title = absTime(item["最后使用"]);
    tr.appendChild(lastCell);
    tr.appendChild(makeNode("td", "", "")).appendChild(makeNode("span", "space-level " + cls, level));

    const actionCell = makeNode("td", "space-actions");
    const result = makeNode("div", "space-result", "");
    /* 2026-11-23（U2）：按钮原来只看「级别 ≠ 不许动」就渲染，不看后端 `可清`。
       后端 `可清` 的判据是「清得动的媒体件还有没有」（space.py L112），缓存为空时它是 false；
       于是空缓存上也挂一颗「清掉」，点了要么回 0 MB、要么报错 —— 看着能点、点了没意义。
       现在：`可直接清` 那档跟着 `可清` 走；`要确认` 那档保留按钮（它的用途是让作者看到
       「为什么不能清」的那句话，点一下就会回来）。 */
    if (level === "不许动") {
      actionCell.appendChild(makeNode("span", "space-forbid-note", "正文/设定集/语料原文，不在这里动"));
    } else if (level === "可直接清" && item["可清"] !== true) {
      const note = makeNode("span", "space-forbid-note", "暂无缓存可清");
      note.title = "这一项现在没有能清掉的媒体件（转写 / OCR 的 json 会一直留着）。";
      actionCell.appendChild(note);
    } else {
      const btn = makeNode("button", "mini", "清掉");
      btn.type = "button";
      btn.onclick = () => cleanRow(item, level, btn, result);
      actionCell.appendChild(btn);
    }
    actionCell.appendChild(result);
    tr.appendChild(actionCell);
    if (item["说明"]) tr.title = String(item["说明"]);
    return tr;
  }

  async function cleanRow(item, level, btn, result) {
    if (btn.disabled) return;
    // 要确认的行：第一次点击只弹确认（后端说明原样），确认后才发 confirm:true。
    // 直接可清的行先发 confirm:false；若后端回 needs_confirm，再转成需确认（下次点击走确认）。
    let confirmFlag = false;
    if (level === "要确认" || btn.dataset.needConfirm === "1") {
      if (!window.confirm(String(item["说明"] || "这东西要你确认一下再清。继续吗？"))) return;
      confirmFlag = true;
    }
    btn.disabled = true;
    result.textContent = "正在清理…";
    try {
      const r = await fetch("/api/space/clean", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ key: item.key, confirm: confirmFlag }),
      });
      let d = null;
      try { d = await r.json(); } catch (_) { d = null; }
      if (d && d.ok === true) {
        result.textContent = "已清 " + fmtBytes(d["清掉字节"]) + "（" + (d["清掉文件数"] || 0) + " 个文件）";
        btn.textContent = "已清理";
        return;                                   // 成功：保持禁用
      }
      if (d && d.code === "needs_confirm") {
        result.textContent = d.message || "还需要你再确认一次。";
        btn.dataset.needConfirm = "1";
        btn.textContent = "确定清掉";
        btn.disabled = false;
        return;
      }
      // forbidden / unknown_item / 其它：message 原样；能重试的保留按钮
      result.textContent = (d && (d.message || d["原因"])) || ("没清成（HTTP " + r.status + "）");
      if (d && (d.code === "forbidden" || d.code === "unknown_item")) return;   // 禁用
      btn.disabled = false;
    } catch (_) {
      result.textContent = "没清成：接口没回应";
      btn.disabled = false;
    }
  }

  /* 2026-11-17 作者定稿：占用**不占侧边栏**。改成设置页底部「数据管理」里的一颗按钮，
   * 点开是一个较大的浮窗、右上角关闭；内容跟原来那张表一样。浮窗由模块自己建，
   * 不依赖 study.html 里的额外结构（模块仍然"自己挂 body"）。 */
  function ensureModal() {
    let m = document.getElementById("spaceModal");
    if (m) return m;
    m = makeNode("div", "space-modal hidden");
    m.id = "spaceModal";
    const box = makeNode("div", "space-modal-box");
    const head = makeNode("div", "space-modal-head");
    head.appendChild(makeNode("h3", "", "管理 Loom 空间占用"));
    const close = makeNode("button", "space-modal-close", "×");
    close.type = "button";
    close.title = "关闭";
    close.onclick = () => m.classList.add("hidden");
    head.appendChild(close);
    box.appendChild(head);
    const body = makeNode("div", "space-modal-body");
    box.appendChild(body);
    m.appendChild(box);
    m.addEventListener("click", (e) => { if (e.target === m) m.classList.add("hidden"); });
    document.body.appendChild(m);
    return m;
  }

  /* 2026-12-11（陈工裁定 A 案·F4；后端已落 space.py：键名以此为准，不再猜）：
     「截断说明」= 完整人话（可能带 ** 强调，显示前剥掉）；
     「截断项」  = 被截断的项 key 数组，如 ["日志"]；
     「截断项数」= 数字；项[i] 里另有「扫描截断」bool 与「已扫文件数」int。
     三级优先：有说明用说明 → 只有项名数组就拼一句 → 其它形状走兜底。不许静默。 */
  function stripStars(s) {
    return String(s || "").replace(/\*\*/g, "").trim();
  }

  function truncSignal(d) {
    if (stripStars(d["截断说明"])) return true;
    const cuts = d["截断项"];
    if (Array.isArray(cuts) ? cuts.length > 0 : !!cuts) return true;
    const n = d["截断项数"];
    return typeof n === "number" && isFinite(n) && n > 0;
  }

  function truncNote(d) {
    /* ① 后端已经给了完整人话 —— 原样用（只剥 **） */
    const why = stripStars(d["截断说明"]);
    if (why) return why;

    /* ② 只有项名数组 */
    const cuts = d["截断项"];
    if (Array.isArray(cuts) && cuts.length) {
      const names = cuts.map((x) => String(x || "").trim()).filter(Boolean);
      if (names.length) return "（" + names.join("、") + "）的扫描超预算没扫完，下面的数字是下限。";
    }

    /* ③ 其它形状的兜底：数字拿不到就说「偏小」，不给假精确数 */
    const num = (v) => (typeof v === "number" && isFinite(v) ? v : null);
    let n = num(cuts);
    if (n == null) n = num(d["截断项数"]);
    if (n == null && cuts && typeof cuts === "object") {
      for (const k of ["已扫文件数", "已扫", "扫描文件数", "文件数", "files"]) {
        if (num(cuts[k]) != null) { n = cuts[k]; break; }
      }
    }
    return n == null ? "扫描超过预算没扫完，下面的数字偏小。" : "已扫 " + n + " 个文件，超过预算没扫完";
  }

  async function render() {
    const m = ensureModal();
    m.classList.remove("hidden");
    const body = m.querySelector(".space-modal-body");
    while (body.firstChild) body.removeChild(body.firstChild);
    const current = ++seq;
    const status = makeNode("p", "muted space-status", "正在统计…");
    body.appendChild(status);

    const midTimer = setTimeout(() => {
      if (current === seq && status.parentNode) {
        status.textContent = "正在统计…（目录大时要等一会）";
      }
    }, 3000);
    let d = null;
    try {
      d = await safeFetch("/api/space", { timeout: 60000 });
    } finally {
      clearTimeout(midTimer);      // 快慢都不留定时器在后台改文案
    }
    if (current !== seq) return;
    status.remove();
    if (!d || d.ok === false) {
      body.appendChild(makeNode("p", "muted", "占用页暂时没展开（接口没回应）。稍后可以再点一次。"));
      return;
    }

    const summary = makeNode("div", "space-summary",
      "总占用 " + fmtBytes(d["总占用"]) + "（" + (d["文件数"] || 0) + " 个文件）");
    if (d["扫描毫秒"] != null) summary.title = "扫描耗时 " + d["扫描毫秒"] + " 毫秒";
    body.appendChild(summary);

    /* ④ 后端没给任何截断信号 → 本项不生效、不报错、不影响既有渲染。 */
    if (truncSignal(d)) body.appendChild(makeNode("p", "muted space-truncated", truncNote(d)));

    const items = Array.isArray(d["项"]) ? d["项"] : [];
    if (!items.length) {
      body.appendChild(makeNode("p", "muted", "没读到可统计的项。"));
      return;
    }
    const wrap = makeNode("div", "space-table-wrap");
    const table = makeNode("table", "space-table");
    const thead = makeNode("thead");
    const trh = makeNode("tr");
    for (const h of ["名称", "路径", "大小", "文件数", "最后使用", "级别", "操作"]) {
      trh.appendChild(makeNode("th", "", h));
    }
    thead.appendChild(trh);
    table.appendChild(thead);
    const tbody = makeNode("tbody");
    for (const item of items) tbody.appendChild(spaceRow(item || {}));
    table.appendChild(tbody);
    wrap.appendChild(table);
    body.appendChild(wrap);
  }

  function init() {
    const btn = document.getElementById("btnSpaceOpen");
    if (btn) btn.onclick = () => { render(); };
  }

  return { render, init };
})();
