// 健康总结页：时间段下拉框自动提交（自选时间段时显示日期框）、“让医迹AI写一段总结”（流式显示，不保存）。
(function () {
  "use strict";
  const ERROR_MARK = "\x1e";
  const CHECK_MARK = "\x1d";

  document.querySelectorAll("select[data-autosubmit]").forEach(function (sel) {
    sel.addEventListener("change", function () {
      const custom = sel.form.querySelector(".sum-custom");
      if (sel.name === "period" && sel.value === "custom") {
        if (custom) custom.hidden = false;
        return;
      }
      if (custom && sel.name === "period") custom.hidden = true;
      if (custom && custom.hidden) custom.querySelectorAll("input").forEach(function (i) { i.disabled = true; });
      sel.form.submit();
    });
  });


  function esc(s) {
    return s.replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function inline(s) {
    return s.replace(/\*\*(.+?)\*\*/g, "<b>$1</b>")
      .replace(/([\d.]+\s*[^\s，。；、]*?\s*)↑/g, '<span class="val-high">$1↑</span>')
      .replace(/([\d.]+\s*[^\s，。；、]*?\s*)↓/g, '<span class="val-low">$1↓</span>');
  }
  // 很小的 Markdown：先转义，再处理标题、列表、粗体
  function md(text) {
    const out = [];
    let list = null;
    esc(text.replace(/字典/g, "指标说明")).split("\n").forEach(function (line) {
      const t = line.trim();
      const h = t.match(/^#{1,6}\s*(.+)$/);
      const li = t.match(/^(?:[-*•]|\d+[.、)])\s+(.+)$/);
      if (li) {
        const tag = /^\d/.test(t) ? "ol" : "ul";
        if (!list || list.tag !== tag) { if (list) out.push("</" + list.tag + ">"); list = { tag: tag }; out.push("<" + tag + ">"); }
        out.push("<li>" + inline(li[1]) + "</li>");
        return;
      }
      if (list) { out.push("</" + list.tag + ">"); list = null; }
      if (h) out.push("<h3>" + inline(h[1]) + "</h3>");
      else if (t) out.push("<p>" + inline(t) + "</p>");
    });
    if (list) out.push("</" + list.tag + ">");
    return out.join("");
  }

  const box = document.querySelector("[data-ai]");
  if (!box || !window.fetch || !window.TextDecoder) return;
  const form = box.querySelector("form");
  const btn = form.querySelector("button");
  const outBox = box.querySelector(".sum-ai-out");
  const wait = box.querySelector(".sum-ai-wait");
  const sec = box.querySelector("[data-sec]");
  const target = box.querySelector(".sum-ai-md");
  const warn = box.querySelector(".sum-ai-warn");

  form.addEventListener("submit", async function (e) {
    e.preventDefault();
    btn.disabled = true;
    outBox.hidden = false; wait.hidden = false; warn.hidden = true;
    target.innerHTML = "";
    const t0 = Date.now();
    const timer = setInterval(function () { sec.textContent = Math.round((Date.now() - t0) / 1000); }, 500);
    let buf = "";
    try {
      const r = await fetch(form.action, { method: "POST", body: new FormData(form), credentials: "same-origin" });
      if (!r.ok) throw new Error(r.status === 400 ? "这段时间没有可以总结的结果" : "出错了（" + r.status + "），请稍后再试");
      const reader = r.body.getReader();
      const dec = new TextDecoder();
      for (;;) {
        const part = await reader.read();
        if (part.done) break;
        buf += dec.decode(part.value, { stream: true });
        wait.hidden = true;
        const cut = Math.min.apply(null, [buf.indexOf(ERROR_MARK), buf.indexOf(CHECK_MARK)].filter(function (i) { return i >= 0; }).concat([buf.length]));
        target.innerHTML = md(buf.slice(0, cut));
      }
      const ei = buf.indexOf(ERROR_MARK);
      if (ei >= 0) throw new Error(buf.slice(ei + 1));
      const ci = buf.indexOf(CHECK_MARK);
      if (ci >= 0) {
        const info = JSON.parse(buf.slice(ci + 1) || "{}");
        if (info.unknown && info.unknown.length) {
          warn.querySelector("[data-nums]").textContent = info.unknown.join("、");
          warn.hidden = false;
        }
      }
    } catch (err) {
      target.innerHTML = '<p class="sum-ai-err">' + esc(String(err.message || err)) + "</p>";
    } finally {
      clearInterval(timer);
      wait.hidden = true;
      btn.disabled = false;
      btn.textContent = "重新生成";
      document.dispatchEvent(new Event("share:stale"));   // 已生成的分享 PDF 里没有这段文字，下次分享时重新生成
    }
  });
})();
