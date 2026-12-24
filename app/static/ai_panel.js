// 右下角“医迹AI”：点击在当前页面右下角打开对话小窗（iframe 里是 /assistant?embed=1），不跳转页面。
// 关闭只是隐藏，回答照常继续；最近的对话记在 sessionStorage，换页后再打开还是那个对话。
// 2026-11-26：换页面时小窗保持打开（位置、大小、对话不变；iframe 会重新加载，正在写的回答在服务器上继续，
// 新页面接上显示）。改大小：拖小窗的上边（高度）、左边（宽度）或左上角（两边）；手机上只拖上边。
// 文字和按钮跟着小窗一起变大变小（iframe 里的 zoom）。大小记在本机（localStorage）。
(() => {
  const buddy = document.querySelector(".ai-buddy[data-panel]");
  if (!buddy) return;
  const KEY = "ai-panel-chat", OPEN_KEY = "ai-panel-open", SIZE_KEY = "ai-panel-size2";
  let panel = null, frame = null, full = null;
  const store = (st, k, v) => { try { if (v == null) st.removeItem(k); else st.setItem(k, v); } catch (e) { /* 无痕模式等 */ } };
  const load = (st, k) => { try { return st.getItem(k); } catch (e) { return null; } };
  // 大小：电脑 {w, h}，手机 {ph}（只有高度），都是像素；没有 = 默认大小（CSS）
  const getSize = () => { try { return JSON.parse(load(localStorage, SIZE_KEY)) || {}; } catch (e) { return {}; } };
  const phone = () => matchMedia("(max-width: 599px)").matches;
  // 默认大小（和 app.css 里 .ai-panel 的默认值一致），文字缩放按“现在 / 默认”的面积算
  const baseW = () => (phone() ? innerWidth - 24 : Math.min(Math.max(300, innerWidth * 0.25), 380));
  const baseH = () => (phone() ? Math.max(340, innerHeight * 0.55) : Math.min(Math.max(380, innerHeight * 0.5), 500));
  const MIN_W = 280, MIN_H = 320;

  function zoom() {   // 文字跟着变：电脑 0.9–1.5 倍，手机 1–1.2 倍（手机上最小 1 倍：输入框小于 16px 时 iOS 会自动放大页面）
    if (!panel || panel.hidden) return;
    const r = panel.getBoundingClientRect();
    if (!r.width) return;
    // 电脑上按宽、高里放大得少的那个算（只拉高时字不变，免得窄窗里一行放不下几个字）；手机上宽度不变，按高度算
    const raw = phone() ? r.height / baseH() : Math.min(r.width / baseW(), r.height / baseH());
    // 手机最多 1.2 倍：宽度不变，再大一行放不下几个字，输入框的提示也会折行（实测 1.47 倍时）
    const z = Math.min(phone() ? 1.2 : 1.5, Math.max(phone() ? 1 : 0.9, raw));
    try { frame.contentDocument.documentElement.style.zoom = String(Math.round(z * 100) / 100); } catch (e) { /* 还没加载完 */ }
  }
  function applySize() {
    if (!panel) return;
    const z = getSize();
    if (phone()) {
      panel.style.width = "";
      panel.style.height = z.ph ? Math.min(Math.max(z.ph, MIN_H), innerHeight - 24) + "px" : "";
    } else {
      panel.style.width = z.w ? Math.min(Math.max(z.w, MIN_W), innerWidth - 24) + "px" : "";
      panel.style.height = z.h ? Math.min(Math.max(z.h, MIN_H), innerHeight - 24) + "px" : "";
    }
    zoom();
  }
  // 拖动条：dx = 改宽度（左边），dy = 改高度（上边）；小窗贴着右下角，往左 / 往上拖变大
  function edge(cls, dx, dy, title) {
    const g = document.createElement("div");
    g.className = "ai-panel-edge " + cls;
    g.title = title; g.setAttribute("aria-hidden", "true");
    g.addEventListener("pointerdown", (e) => {
      if (e.button !== 0) return;
      e.preventDefault();
      const r = panel.getBoundingClientRect(), x0 = e.clientX, y0 = e.clientY;
      const useW = dx && !phone();
      panel.classList.add("is-resizing");   // 拖动时 iframe 不接收鼠标，否则一进 iframe 就断了
      g.setPointerCapture(e.pointerId);
      const move = (ev) => {
        if (useW) panel.style.width = Math.max(MIN_W, Math.min(innerWidth - 24, r.width + x0 - ev.clientX)) + "px";
        if (dy) panel.style.height = Math.max(MIN_H, Math.min(innerHeight - 24, r.height + y0 - ev.clientY)) + "px";
        zoom();
      };
      const up = () => {
        g.removeEventListener("pointermove", move); g.removeEventListener("pointerup", up); g.removeEventListener("pointercancel", up);
        panel.classList.remove("is-resizing");
        const b = panel.getBoundingClientRect(), z = getSize();
        if (phone()) z.ph = Math.round(b.height);
        else { z.w = Math.round(b.width); z.h = Math.round(b.height); }
        store(localStorage, SIZE_KEY, JSON.stringify(z));
        applySize();
      };
      g.addEventListener("pointermove", move); g.addEventListener("pointerup", up); g.addEventListener("pointercancel", up);
    });
    return g;
  }

  const embedPath = () => {   // 小窗当前显示的对话（同源，可以直接读 iframe 的地址）
    try {
      const p = frame.contentWindow.location.pathname;
      if (/^\/assistant(\/c\/\d+)?$/.test(p)) return p;
    } catch (e) { /* 还没加载完 */ }
    return null;
  };
  const remember = () => {
    const p = frame && embedPath();
    if (!p) return;
    try { sessionStorage.setItem(KEY, p); } catch (e) { /* 存不了就算了 */ }
  };
  const startPath = () => {
    let p = null;
    try { p = sessionStorage.getItem(KEY); } catch (e) { p = null; }
    return p && /^\/assistant(\/c\/\d+)?$/.test(p) ? p : "/assistant";
  };

  function build() {
    panel = document.createElement("section");
    panel.className = "ai-panel";
    panel.setAttribute("role", "dialog");
    panel.setAttribute("aria-label", "医迹AI 对话");
    panel.hidden = true;
    const head = document.createElement("div");
    head.className = "ai-panel-head";
    const face = buddy.querySelector("svg.ai-face").cloneNode(true);
    face.querySelectorAll("[id]").forEach((n) => { n.id = "aip" + n.id; });   // 渐变 id 不能和右下角那个重复
    face.innerHTML = face.innerHTML.replace(/url\(#aib/g, "url(#aipaib");
    face.setAttribute("class", "ai-face ai-panel-face");
    const title = document.createElement("b");
    title.textContent = "医迹AI";
    full = document.createElement("a");
    full.className = "ai-panel-btn";
    full.href = "/assistant";
    full.title = "打开完整页面"; full.setAttribute("aria-label", "打开完整页面");
    full.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M14 4h6v6M20 4l-7 7M10 20H4v-6M4 20l7-7"/></svg>';
    full.addEventListener("click", () => { full.href = embedPath() || "/assistant"; });
    const close = document.createElement("button");
    close.type = "button";
    close.className = "ai-panel-btn";
    close.title = "关闭"; close.setAttribute("aria-label", "关闭");
    close.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>';
    close.addEventListener("click", hide);
    head.append(face, title, full, close);
    frame = document.createElement("iframe");
    frame.title = "医迹AI 对话";
    frame.src = startPath() + "?embed=1";
    frame.addEventListener("load", remember);
    frame.addEventListener("load", () => {   // 每次加载（换对话、换页面）都按现在的大小设文字缩放
      zoom();
      // 缩放改变了页面高度：页面自己滚到底是在缩放之前，这里再滚一次（否则会显示“↓ 新内容”）
      try { const d = frame.contentDocument; frame.contentWindow.scrollTo(0, d.documentElement.scrollHeight); } catch (e) { /* 忽略 */ }
    });
    panel.append(head, frame, edge("ai-edge-top", 0, 1, "拖动调整高度"), edge("ai-edge-left", 1, 0, "拖动调整宽度"),
                 edge("ai-edge-corner", 1, 1, "拖动调整大小"));
    document.body.append(panel);
    applySize();
    addEventListener("resize", applySize);
  }

  function show(instant) {
    if (!panel) build();
    panel.hidden = false;
    buddy.hidden = true;
    document.body.classList.add("ai-panel-open");
    store(sessionStorage, OPEN_KEY, "1");
    applySize();
    if (instant) {   // 换页面后接着显示：不播放弹出 / 淡入动画（否则每次换页都闪一下）
      panel.classList.add("no-anim", "is-open");
      requestAnimationFrame(() => requestAnimationFrame(() => panel.classList.remove("no-anim")));
    }
    else requestAnimationFrame(() => panel.classList.add("is-open"));
    if (instant) return;   // 换页面后不抢焦点（用户可能正在看新页面）
    // 打开后光标直接进输入框（iframe 还没加载完时，加载完再放）
    const focusInput = () => { try { frame.contentDocument.getElementById("as-q").focus({ preventScroll: true }); } catch (e) { /* 忽略 */ } };
    if (frame.contentDocument && frame.contentDocument.readyState === "complete") focusInput();
    else frame.addEventListener("load", focusInput, { once: true });
  }
  function hide() {
    if (!panel || panel.hidden) return;
    remember();
    panel.classList.remove("is-open");
    panel.hidden = true;
    buddy.hidden = false;
    store(sessionStorage, OPEN_KEY, null);
    document.body.classList.remove("ai-panel-open");
    buddy.focus();
  }

  buddy.addEventListener("click", (e) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey || e.button === 1) return;   // 想在新标签打开整页就照常
    e.preventDefault();
    show();
  });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && panel && !panel.hidden) hide(); });
  window.addEventListener("message", (e) => {
    if (e.origin === location.origin && e.data === "ai-panel-close") hide();
  });
  window.addEventListener("pagehide", remember);
  // 上一页小窗开着 → 这一页也开着
  if (load(sessionStorage, OPEN_KEY) === "1") show(true);
})();
