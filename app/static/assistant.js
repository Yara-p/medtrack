// 健康助手：输入框、“＋”带入检查结果、逐字显示本机模型的回答。
(() => {
  const root = document.getElementById("as");
  if (!root) return;
  const $ = (id) => document.getElementById(id);
  const form = $("as-form"), q = $("as-q"), msgs = $("as-msgs"), send = $("as-send");
  const pop = $("as-pop"), plus = $("as-plus"), chip = $("as-chip"), chipText = $("as-chip-text");
  const popMsg = $("as-pop-msg"), attachBtn = $("as-attach"), formErr = $("as-formerr");
  const embed = root.dataset.embed === "1";   // 其他页面右下角小窗（iframe）里的版本
  const more = $("as-more");
  const ERROR_MARK = "\x1e";
  let links = {};
  try { links = JSON.parse($("as-links").textContent || "{}"); } catch (e) { links = {}; }
  let attach = null;      // {member, scope, abnormal, label}
  let preview = null;     // 弹窗里当前选择的预览结果
  let busy = false;

  // —— 简单、安全的 Markdown：先转义，再处理标题、列表、加粗、箭头和指标链接 ——
  const esc = (s) => s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const VALUE = "([<>≤≥]?\\d+(?:\\.\\d+)?(?:\\s?[A-Za-zμµ%/^²·×*\\d]+)?)";
  function inline(text, used) {
    let s = esc(text);
    const holes = [];
    // 占位符用私用区字符（不含数字，后面的数值正则不会误配）
    const hold = (html) => { holes.push(html); return String.fromCharCode(0xE000 + holes.length - 1); };
    // 指标名 → 说明页链接（长名字先换；每条回答每个名字只链接第一次）
    Object.keys(links).sort((a, b) => b.length - a.length).forEach((name) => {
      if (used.has(name)) return;
      const n = esc(name), i = s.indexOf(n);
      if (i < 0) return;
      used.add(name);
      const [code, member] = links[name];
      const href = "/items/" + encodeURIComponent(code) + (member ? "?member=" + member : "");
      // 小窗里点指标名：在原页面打开说明页，不在小窗里跳转
      s = s.slice(0, i) + hold('<a href="' + href + '"' + (embed ? ' target="_top"' : "") + ">" + n + "</a>") + s.slice(i + n.length);
    });
    s = s.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
    // 偏高 ↑ 红、偏低 ↓ 蓝；箭头前面紧挨着数值（和单位）时一起着色
    s = s.replace(new RegExp("(?:" + VALUE + "\\s*)?([↑↓])", "g"), (_, v, arrow) =>
      '<span class="' + (arrow === "↑" ? "hi" : "lo") + '">' + (v ? v + " " : "") + arrow + "</span>");
    return s.replace(/[-]/g, (c) => holes[c.charCodeAt(0) - 0xE000] ?? c);
  }
  function markdown(src) {
    const used = new Set(), out = [];
    let list = null, para = [];
    // 用户不懂“字典”：模型偶尔仍会提到，显示时换成“指标说明”
    src = src.replace(/字典说明|字典/g, "指标说明");
    const flushPara = () => { if (para.length) { out.push("<p>" + para.join("<br>") + "</p>"); para = []; } };
    const flushList = () => { if (list) { out.push("<" + list.tag + ">" + list.items.join("") + "</" + list.tag + ">"); list = null; } };
    src.replace(/\r/g, "").split("\n").forEach((raw) => {
      const line = raw.trim();
      let m;
      if (!line) { flushPara(); flushList(); return; }
      if ((m = line.match(/^#{1,6}\s*(.+)$/))) { flushPara(); flushList(); out.push("<h3>" + inline(m[1], used) + "</h3>"); return; }
      if ((m = line.match(/^(?:[-*•]|(\d+)[.、)])\s+(.+)$/))) {
        flushPara();
        const tag = m[1] ? "ol" : "ul";
        if (!list || list.tag !== tag) { flushList(); list = { tag, items: [] }; }
        // 编号列表中间夹着小列表时，保留模型写的编号（否则每段都从 1 开始）
        list.items.push((m[1] ? '<li value="' + m[1] + '">' : "<li>") + inline(m[2], used) + "</li>");
        return;
      }
      if (/^[-*_]{3,}$/.test(line)) { flushPara(); flushList(); return; }
      flushList();
      para.push(inline(line, used));
    });
    flushPara(); flushList();
    return out.join("");
  }
  const renderMd = (el) => { el.innerHTML = markdown(el.dataset.src ?? el.textContent); };
  document.querySelectorAll("[data-md]").forEach((el) => { el.dataset.src = el.textContent; renderMd(el); });

  // —— 小工具 ——
  const toBottom = () => window.scrollTo({ top: document.body.scrollHeight });
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  const showErr = (t) => { formErr.textContent = t || ""; formErr.hidden = !t; };
  function autosize() { q.style.height = "auto"; q.style.height = Math.min(q.scrollHeight, 180) + "px"; }
  q.addEventListener("input", autosize);
  const DRAFT_KEY = "as-draft:" + (root.dataset.chat || "new");
  const saveDraft = () => { try { if (q.value) sessionStorage.setItem(DRAFT_KEY, q.value); else sessionStorage.removeItem(DRAFT_KEY); } catch (e) { /* 存不了就算了 */ } };
  try { const v = sessionStorage.getItem(DRAFT_KEY); if (v && !q.value) { q.value = v; autosize(); } } catch (e) { /* 忽略 */ }
  q.addEventListener("input", saveDraft);

  // —— “＋”：带入检查结果 ——
  const hist = $("as-hist");
  const setPop = (open) => {
    pop.hidden = !open; plus.setAttribute("aria-expanded", String(open));
    if (open) { if (hist) hist.open = false; refreshPreview(); }
  };
  plus.addEventListener("click", () => setPop(pop.hidden));
  if (hist) hist.addEventListener("toggle", () => { if (hist.open) setPop(false); });
  document.addEventListener("click", (e) => {
    if (!pop.hidden && !pop.contains(e.target) && !plus.contains(e.target) && !e.target.closest(".as-cards")) setPop(false);
    // 历史对话：点别处收起（删除时的确认框在页面最上层，不算“别处”）
    if (hist && hist.open && !hist.contains(e.target) && !e.target.closest("dialog")) hist.open = false;
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!pop.hidden) { setPop(false); plus.focus(); }
    else if (hist && hist.open) { hist.open = false; hist.querySelector("summary").focus(); }
    else if (embed && !document.querySelector("dialog[open]")) parent.postMessage("ai-panel-close", location.origin);
  });
  const choice = () => {
    const m = pop.querySelector("input[name=att_member]:checked"), s = pop.querySelector("input[name=att_scope]:checked");
    const a = pop.querySelector("input[name=att_abnormal]");
    return { member: m ? m.value : "", scope: s ? s.value : "latest", abnormal: a && a.checked ? 1 : 0 };
  };
  let seq = 0;
  async function refreshPreview() {
    if (!attachBtn) return;
    const c = choice(), mine = ++seq;
    attachBtn.disabled = true; preview = null; popMsg.textContent = "正在统计…"; popMsg.classList.remove("is-err");
    try {
      const r = await fetch(`/assistant/attach?member=${encodeURIComponent(c.member)}&scope=${c.scope}&abnormal=${c.abnormal ? 1 : ""}`);
      const d = await r.json();
      if (mine !== seq) return;
      if (!d.ok) { popMsg.textContent = d.error; popMsg.classList.add("is-err"); return; }
      preview = { ...c, label: d.label };
      popMsg.textContent = (d.n_items || !d.n_imaging ? `将带入 ${d.n_items} 项结果` : "将带入") + (d.n_abnormal ? `，其中 ${d.n_abnormal} 项异常过` : "") + (d.n_meds ? `，以及 ${d.n_meds} 条用药记录` : "") + (d.n_imaging ? (d.n_items ? `，以及 ${d.n_imaging} 项影像检查` : ` ${d.n_imaging} 项影像检查`) : "") + "。";
      attachBtn.disabled = false;
    } catch (e) { if (mine === seq) { popMsg.textContent = "统计失败，请重试"; popMsg.classList.add("is-err"); } }
  }
  pop.addEventListener("change", refreshPreview);
  if (attachBtn) attachBtn.addEventListener("click", () => {
    if (!preview) return;
    attach = preview; chipText.textContent = attach.label; chip.hidden = false; setPop(false); q.focus();
  });
  $("as-unchip").addEventListener("click", () => { attach = null; chip.hidden = true; q.focus(); });

  // 开始页的卡片：填入问题；需要检查结果而还没带入时，打开“＋”
  document.querySelectorAll(".as-cards button").forEach((b) => b.addEventListener("click", () => {
    q.value = b.dataset.q; autosize();
    if (b.dataset.need && !attach) {
      const s = b.dataset.scope && pop.querySelector(`input[name=att_scope][value=${b.dataset.scope}]`);
      if (s) s.checked = true;
      setPop(true);
    } else q.focus();
  }));

  // —— 发送 ——
  q.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing && matchMedia("(pointer: fine)").matches) { e.preventDefault(); form.requestSubmit(); }
  });
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (busy) return;
    const text = q.value.trim();
    if (!text) { q.focus(); return; }
    showErr("");
    busy = true; send.disabled = true;
    try {
      const r = await fetch("/assistant/send", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ chat_id: root.dataset.chat || null, text, attach: attach && { member: attach.member, scope: attach.scope, abnormal: attach.abnormal } }),
      });
      const d = await r.json().catch(() => ({ error: "发送失败，请重试" }));
      if (!r.ok) { showErr(d.error || "发送失败，请重试"); busy = false; send.disabled = false; return; }
      if (!root.dataset.chat) { root.dataset.chat = d.chat_id; history.replaceState(null, "", d.url + (embed ? "?embed=1" : "")); }
      const start = $("as-start"); if (start) start.remove();
      Object.assign(links, d.links || {});
      if (d.attach_label) {
        const a = el("div", "bub-att"); a.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M21 12l-8.5 8.5a5 5 0 0 1-7-7L14 5a3.5 3.5 0 0 1 5 5l-8.5 8.5a2 2 0 0 1-3-3L15 8"/></svg>';
        a.append(d.attach_label); msgs.append(a);
      }
      msgs.append(el("div", "bub-user", text));
      (d.alerts || []).forEach((x) => { const box = el("div", "as-alert"); box.setAttribute("role", "alert"); box.append(el("b", null, x.title), x.text); msgs.append(box); });
      q.value = ""; autosize(); attach = null; chip.hidden = true;
      try { sessionStorage.removeItem(DRAFT_KEY); } catch (e) { /* 忽略 */ }
      toBottom();
      await reply();
    } catch (err) { showErr("发送失败，请检查网络后重试"); }
    busy = false; send.disabled = false;
  });

  // —— 代用户操作的待确认卡片（services/assistant_actions.py）：模型只生成卡片，用户点“确认”才保存 ——
  const ACTION_MARK = "\x1d";
  const ACT_OK = { members: "确认提交", meds: "确认提交", events: "确认提交" };   // 2026-11-26 用户要求统一叫“确认提交”
  const itemName = (type, it) => (type === "events" ? it.title : it.name) || "";
  // 卡片像一条对话：说明 + 名单 + 追问 + 两个按钮；没有输入框，补充和更正都在对话里说（2026-11-19 用户要求）
  function renderCard(box, errText) {
    const id = box.dataset.id;
    let a;
    try { a = JSON.parse(box.dataset.action); } catch (e) { return; }
    box.replaceChildren();
    box.className = "as-action is-" + a.status;
    if (a.status === "replaced") return;   // 已被下面更新后的卡片替代：不再显示
    const names = (a.items || []).map((it) => itemName(a.type, it)).join("、");
    if (a.status === "done") {
      const p = el("p", "as-act-sum");
      p.append("✓ " + (a.done_text || (a.type === "members" ? "已添加到家庭成员：" : "已记录：")));
      (a.done || []).forEach((d, i) => {
        if (i) p.append("、");
        const link = el("a", null, d.label); link.href = d.href; if (embed) link.target = "_top"; p.append(link);
      });
      box.append(p);
      return;
    }
    if (a.status === "cancelled") {
      // 修改 / 反馈卡片（有 args）用卡片开头那句说明，新增卡片用名单
      const what = a.args && a.text ? a.text.intro.replace(/^好的，/, "").replace(/[：:]$/, "") : names;
      box.append(el("p", "as-act-sum", "已取消：" + what)); return;
    }
    const t = a.text || { intro: "", lines: (a.items || []).map((it) => itemName(a.type, it)), note: "" };
    if (t.intro) box.append(el("p", "as-act-intro", t.intro));
    const ul = el("ul", "as-act-list");
    (t.lines || []).forEach((line) => ul.append(el("li", null, line)));
    if (ul.children.length) box.append(ul);   // 重名卡片没有名单，只有“已经有X了，要编辑吗？”
    if (t.note) box.append(el("p", "as-act-note", t.note));
    const ctl = controls(a, id, box);
    if (ctl) box.append(ctl);
    (a.ask || []).forEach((q) => box.append(el("p", "as-act-ask", q)));
    if (errText) box.append(el("p", "as-act-err", errText));
    const btns = el("div", "as-act-btns");
    const ok = el("button", "btn-primary", a.ok || ACT_OK[a.type] || "确认"); ok.type = "button";
    ok.hidden = a.ready === false;   // 修改卡片还没找到要改的记录或缺信息：先在对话里补充
    const no = el("button", "btn-quiet", "取消"); no.type = "button";
    btns.append(ok, no);
    box.append(btns);
    const post = async (op) => {
      ok.disabled = no.disabled = true;
      try {
        const r = await fetch(`/assistant/m/${id}/action`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ op }) });
        const d = await r.json().catch(() => ({}));
        if (d.action) box.dataset.action = JSON.stringify(d.action);
        renderCard(box, d.ok ? "" : (d.error || "保存失败，请重试"));
      } catch (e) { renderCard(box, "保存失败，请检查网络后重试"); }
      updateMore();
    };
    ok.addEventListener("click", () => post("confirm"));
    no.addEventListener("click", () => post("cancel"));
  }
  // 卡片上直接选：性别按钮、出生日期、“与XX的关系”下拉；用药/事件选家人和日期（2026-11-26 用户要求）。
  // 选了马上存进卡片（不经过模型），也可以在对话里说；最后仍要点“确认”才保存。
  let RELS = [];
  try { RELS = JSON.parse(root.dataset.relations || "[]"); } catch (e) { RELS = []; }
  const TODAY = root.dataset.today || "";
  function controls(a, id, box) {
    if (a.args || a.dup || !["members", "meds", "events"].includes(a.type)) return null;   // 修改 / 反馈 / 重名卡片没有控件
    const wrap = el("div", "as-act-ctls");
    const set = async (index, field, value) => {
      wrap.querySelectorAll("button, select, input").forEach((x) => { x.disabled = true; });
      try {
        const r = await fetch(`/assistant/m/${id}/set`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ index, field, value }) });
        const d = await r.json().catch(() => ({}));
        if (d.action) box.dataset.action = JSON.stringify(d.action);
        renderCard(box, d.ok ? "" : (d.error || "没改成，请重试"));
      } catch (e) { renderCard(box, "没改成，请检查网络后重试"); }
    };
    const dateBox = (label, value, onChange) => {
      const lb = el("label", "as-ctl"); lb.append(el("span", null, label));
      const inp = el("input"); inp.type = "date"; inp.value = value || ""; if (TODAY) inp.max = TODAY;
      inp.addEventListener("change", () => onChange(inp.value));
      lb.append(inp); return lb;
    };
    const select = (label, options, current, onChange) => {
      const lb = el("label", "as-ctl"); lb.append(el("span", null, label));
      const sel = el("select");
      options.forEach(([v, t, disabled]) => { const o = el("option", null, t); o.value = v; o.disabled = !!disabled; if (String(v) === String(current ?? "")) o.selected = true; sel.append(o); });
      sel.addEventListener("change", () => onChange(sel.value));
      lb.append(sel); return lb;
    };
    if (a.type === "members") {
      const holder = a.holder || "你";
      (a.items || []).forEach((it, i) => {
        const row = el("div", "as-act-ctl");
        if (a.items.length > 1) row.append(el("b", "as-ctl-name", it.name));
        const g = el("span", "as-seg"); g.setAttribute("role", "group"); g.setAttribute("aria-label", it.name + "的性别");
        [["male", "男"], ["female", "女"]].forEach(([v, t]) => {
          const b = el("button", null, t); b.type = "button"; b.setAttribute("aria-pressed", String(it.gender === v));
          b.addEventListener("click", () => { if (it.gender !== v) set(i, "gender", v); });
          g.append(b);
        });
        row.append(g);
        row.append(dateBox(it.est_age ? "出生日期（按年龄估算）" : "出生日期", it.birth_date, (v) => set(i, "birth_date", v)));
        const opts = [["", "（不填）"]].concat(RELS.map((r) => [r, r]));
        if (it.relation && !RELS.includes(it.relation)) opts.push([it.relation, it.relation]);
        row.append(select("与" + holder + "的关系", opts, it.relation || "", (v) => set(i, "relation", v)));
        wrap.append(row);
      });
    } else {
      const row = el("div", "as-act-ctl");
      const opts = (a.member_id == null ? [["", "请选择", true]] : []).concat((a.members || []).map((m) => [m.id, m.name]));
      row.append(select("哪位家人", opts, a.member_id ?? "", (v) => set(0, "member", v)));
      const key = a.type === "meds" ? "start" : "date";
      (a.items || []).forEach((it, i) => {
        const label = (a.items.length > 1 ? itemName(a.type, it) + "：" : "") + (a.type === "meds" ? "开始日期" : "日期");
        row.append(dateBox(label, it[key], (v) => set(i, key, v)));
      });
      wrap.append(row);
    }
    return wrap;
  }
  const addCard = (id, action) => {
    // 新卡片出来后，页面上还没确认的旧卡片作废（服务器端也已经改了）
    msgs.querySelectorAll(".as-action.is-draft").forEach((old) => {
      try { const a = JSON.parse(old.dataset.action); a.status = "replaced"; old.dataset.action = JSON.stringify(a); renderCard(old); } catch (e) { /* 忽略 */ }
    });
    const box = el("div", "as-action"); box.dataset.id = id; box.dataset.action = JSON.stringify(action);
    msgs.append(box); renderCard(box);
    return box;
  };
  msgs.querySelectorAll(".as-action[data-action]").forEach((b) => renderCard(b));

  // —— “↓ 新内容”：回答输出时页面不跟着滚（人读得比模型写得慢），下面还有没看到的内容就显示这个按钮 ——
  const hiddenBelow = () => {
    const last = msgs.lastElementChild;
    return !!last && last.getBoundingClientRect().bottom > form.getBoundingClientRect().top + 8;
  };
  const updateMore = () => { more.hidden = !hiddenBelow(); };
  window.addEventListener("scroll", updateMore, { passive: true });
  window.addEventListener("resize", updateMore);
  more.addEventListener("click", () => { window.scrollTo({ top: document.body.scrollHeight, behavior: "smooth" }); });

  // —— 思考进度：第一个字出来前的估算进度条（按上次等第一个字用的时间估，最多到 95%） ——
  const TTFT_KEY = "as-ttft";
  const guessTtft = () => {
    let v = 0;
    try { v = Number(localStorage.getItem(TTFT_KEY)) || 0; } catch (e) { v = 0; }
    return Math.min(Math.max(v || 10, 4), 60);
  };
  const saveTtft = (sec) => { try { localStorage.setItem(TTFT_KEY, String(Math.round(sec * 10) / 10)); } catch (e) { /* 无痕模式等 */ } };

  // —— 逐字显示回答 ——
  async function reply() {
    const wait = el("div", "as-think");
    wait.setAttribute("role", "status");
    const top = el("div", "as-think-top");
    const secs = el("span", "as-think-sec", "");
    top.append(el("span", "dots", null), el("b", null, "医迹AI 正在思考…"), secs);
    top.firstChild.innerHTML = "<i></i><i></i><i></i>";
    const bar = el("div", "as-bar"), fill = el("i");
    bar.append(fill);
    wait.append(top, bar);
    msgs.append(wait); toBottom();
    const t0 = Date.now(), est = guessTtft();
    let slow = "";
    const step = () => {
      const t = (Date.now() - t0) / 1000;
      fill.style.width = (95 * (1 - Math.exp(-t / est))).toFixed(1) + "%";
      secs.textContent = `已用 ${Math.round(t)} 秒${slow}`;
    };
    step();
    const tick = setInterval(step, 250);
    let bot = null, md = null, buf = "", frame = 0;
    const textOf = () => { const i = buf.indexOf(ACTION_MARK); return i >= 0 ? buf.slice(0, i) : buf; };
    const paint = () => { frame = 0; md.dataset.src = textOf(); renderMd(md); updateMore(); };
    try {
      const r = await fetch(`/assistant/c/${root.dataset.chat}/reply`, { method: "POST" });
      if (!r.ok) {
        const d = await r.json().catch(() => ({}));
        if (d.answered) { location.reload(); return; }   // 打开页面时还在回答，现在已经答完：刷新显示
        throw new Error(d.error || "回答失败，请重试");
      }
      if (r.headers.get("X-Busy") === "1") slow = "（正在识别检查单，回答会慢一些）";
      const reader = r.body.getReader(), dec = new TextDecoder();
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        const cut = buf.indexOf(ERROR_MARK);
        if (cut >= 0) { throw new Error(buf.slice(cut + 1) || "回答失败，请重试"); }
        if (!bot && textOf().trim()) {
          // 第一个字到了：回答从思考框的位置开始；之后页面不再自动滚动，由用户自己往下拉
          clearInterval(tick); saveTtft((Date.now() - t0) / 1000); wait.remove();
          bot = el("div", "bub-bot"); md = el("div", "md"); bot.append(md, el("div", "bub-foot", "以上内容由 AI 生成，仅供参考，不能代替医生的诊断和治疗"));
          msgs.append(bot);
        }
        if (bot && !frame) frame = requestAnimationFrame(paint);
      }
      buf += dec.decode();
      if (bot) paint();
      const am = buf.indexOf(ACTION_MARK);
      if (am >= 0) {
        let d = null;
        try { d = JSON.parse(buf.slice(am + 1)); } catch (e) { d = null; }
        // 出现卡片时，模型自己写的那段话不显示（卡片本身就是这一轮的回答）
        // keep：还在等确认的卡片重新带在这条回答后面，回答文字保留
        if (d && d.action) { wait.remove(); if (bot && !d.keep) bot.remove(); addCard(d.id, d.action); updateMore(); }
        if (d && d.code && bot) { const foot = bot.querySelector(".bub-foot"); if (foot) foot.remove(); }   // 代码写的一句话，不是 AI 生成
        if (d && d.update) {   // 对话里说了“确认”/“取消”：上面那张卡片跟着变
          const card = msgs.querySelector(`.as-action[data-id="${d.update.id}"]`);
          if (card) { card.dataset.action = JSON.stringify(d.update.action); renderCard(card, d.update.error || ""); }
        }
      }
    } catch (err) {
      const box = el("div", "as-err", err.message || "回答失败，请重试"); box.setAttribute("role", "alert");
      if (bot) bot.after(box); else msgs.append(box);
    } finally { clearInterval(tick); wait.remove(); updateMore(); }
  }

  // 打开页面时最后一条是还没回答的问题（例如上次回答前刷新了页面）→ 接着回答
  if (root.dataset.pending === "1" && root.dataset.chat) { toBottom(); busy = true; send.disabled = true; reply().finally(() => { busy = false; send.disabled = false; }); }
  else if (root.dataset.chat) toBottom();
})();
