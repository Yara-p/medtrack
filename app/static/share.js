/* 分享 PDF（/trends/share）。全部在浏览器里完成，数据不发到任何地方：
   1. 每个趋势图用 trend.js 的同一套配置画成固定 720×220 的静态图片（放进预览）；
   2. 点“分享 PDF”：html2canvas 把 #share-doc 里每一块（抬头、用药、每个指标、免责声明）分别截图，
      按 A4 排页（一块放不下就换页，不把一个指标切开；单块比一页还高时才切），每页转成 JPEG；
   3. 自己写的小函数把这些 JPEG 拼成 PDF；
   4. 再点一次按钮 → navigator.share 发到微信、短信等（iPhone 只允许在点按钮的那一下打开分享面板，
      生成要几秒，所以分两下）；浏览器不支持分享文件时改为下载。 */
(function () {
  "use strict";
  var doc = document.getElementById("share-doc");
  var btn = document.getElementById("share-btn");
  var status = document.getElementById("share-status");
  if (!doc || !btn) return;
  var btnText = btn.querySelector(".share-btn-text");
  var LABEL = btnText.textContent;
  var CHART_W = 720, CHART_H = 220;
  var PAGE_W = 1240, PAGE_H = 1754;           // A4，150 dpi
  var MARGIN_X = 72, TOP = 80, BOTTOM = 110, GAP = 18;
  var CONTENT_W = PAGE_W - 2 * MARGIN_X;
  var file = null, busy = false;
  var TITLE = btn.dataset.title || "指标记录";   // 健康总结页也用这个脚本（data-title="健康总结"）

  function say(t) { status.textContent = t; }
  function setBtn(text, disabled) { btnText.textContent = text; btn.disabled = !!disabled; }

  // —— 1. 趋势图 → 静态图片 ——
  var host = document.createElement("div");   // 屏幕外画图用
  host.style.cssText = "position:absolute;left:-10000px;top:0;width:" + CHART_W + "px;height:" + CHART_H + "px;";
  document.body.appendChild(host);

  function drawCharts() {
    if (!doc.querySelector(".sd-chart")) return true;   // 没有图（如健康总结页）
    if (!window.echarts || !window.trendChartOption) return false;
    var hideMarks = doc.classList.contains("hide-meds");
    doc.querySelectorAll(".sd-chart").forEach(function (box) {
      var data = JSON.parse(box.parentNode.querySelector(".sd-chart-data").textContent);
      var el = document.createElement("div");
      el.style.cssText = "width:" + CHART_W + "px;height:" + CHART_H + "px;";
      el.dataset.full = "1";
      el.dataset.noclick = "1";
      if (hideMarks) el.dataset.hideMarks = "1";
      host.appendChild(el);
      var chart = echarts.init(el, null, { renderer: "canvas", width: CHART_W, height: CHART_H, devicePixelRatio: 2 });
      chart.setOption(window.trendChartOption(el, data));
      var img = new Image();
      img.alt = box.getAttribute("aria-label") || "";
      img.width = CHART_W; img.height = CHART_H;
      img.src = chart.getDataURL({ type: "png", pixelRatio: 2, backgroundColor: "#fff" });
      chart.dispose();
      host.removeChild(el);
      box.replaceChildren(img);
    });
    return true;
  }

  // —— 选项：勾掉的内容加 hide-* 类，不显示也不画进 PDF ——
  document.querySelectorAll(".share-opts input[data-hide]").forEach(function (box) {
    box.addEventListener("change", function () {
      doc.classList.toggle("hide-" + box.dataset.hide, !box.checked);
      if (box.dataset.hide === "meds") drawCharts();   // 图上的 💊 / ⚑ 也一起去掉或加回
      file = null;                                      // 内容变了，要重新生成
      if (!busy) { setBtn(LABEL); say(""); }
    });
  });

  // —— 2. 截图、排页 ——
  function toJpeg(canvas) {
    return new Promise(function (ok, fail) {
      canvas.toBlob(function (b) {
        if (!b) return fail(new Error("jpeg"));
        b.arrayBuffer().then(function (buf) { ok(new Uint8Array(buf)); }, fail);
      }, "image/jpeg", 0.88);
    });
  }

  function capture(block) {
    return html2canvas(block, {
      scale: 2, backgroundColor: "#ffffff", logging: false, windowWidth: 1024,
      ignoreElements: function (el) {
        return el.matches && el.matches(".topbar, .site-footer, .ai-buddy, .ai-panel, .share-tools, .bench-banner, .no-pdf");
      },
      onclone: function (d) { var x = d.getElementById("share-doc"); if (x) x.classList.add("sd-capture"); },
    });
  }

  async function makePdf() {
    var blocks = Array.prototype.filter.call(doc.querySelectorAll(".sd-block"), function (b) { return b.offsetParent !== null; });
    var page = document.createElement("canvas");
    page.width = PAGE_W; page.height = PAGE_H;
    var ctx = page.getContext("2d");
    var pages = [], y = TOP, used = false;
    var stamp = btn.dataset.today || "";

    function blank() { ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, PAGE_W, PAGE_H); y = TOP; used = false; }
    async function flush() {
      ctx.fillStyle = "#8A989E";
      ctx.font = "20px -apple-system, 'PingFang SC', 'Microsoft YaHei', sans-serif";
      ctx.textAlign = "center";
      ctx.fillText("医迹 · " + TITLE + " · " + stamp + " · 第 " + (pages.length + 1) + " 页", PAGE_W / 2, PAGE_H - 50);
      pages.push({ w: PAGE_W, h: PAGE_H, bytes: await toJpeg(page) });
      blank();
    }
    blank();
    for (var i = 0; i < blocks.length; i++) {
      say("正在生成 PDF（" + (i + 1) + " / " + blocks.length + "）…");
      var c = await capture(blocks[i]);
      var k = CONTENT_W / c.width, h = c.height * k, room = PAGE_H - BOTTOM;
      if (used && y + h > room) await flush();
      if (y + h <= room) {
        ctx.drawImage(c, MARGIN_X, y, CONTENT_W, h);
        y += h + GAP; used = true;
      } else {  // 一块比一整页还高：按页切开
        var src = 0;
        while (src < c.height) {
          var take = Math.min(c.height - src, (room - y) / k);
          ctx.drawImage(c, 0, src, c.width, take, MARGIN_X, y, CONTENT_W, take * k);
          src += take; y += take * k + GAP; used = true;
          if (src < c.height) await flush();
        }
      }
      c.width = c.height = 0;  // 释放内存（手机上很重要）
    }
    if (used) await flush();
    return pages;
  }

  // —— 3. JPEG 页 → PDF ——
  function buildPdf(pages) {
    var enc = new TextEncoder(), parts = [], len = 0, offsets = [];
    function push(x) { var b = typeof x === "string" ? enc.encode(x) : x; parts.push(b); len += b.length; }
    function obj(n, body, stream) {
      offsets[n] = len;
      push(n + " 0 obj\n" + body + "\n");
      if (stream) { push("stream\n"); push(stream); push("\nendstream\n"); }
      push("endobj\n");
    }
    var W = 595.28, H = 841.89, count = 2 + pages.length * 3;
    push("%PDF-1.4\n%âãÏÓ\n");
    obj(1, "<< /Type /Catalog /Pages 2 0 R >>");
    var kids = pages.map(function (_, i) { return (3 + i * 3) + " 0 R"; }).join(" ");
    obj(2, "<< /Type /Pages /Kids [" + kids + "] /Count " + pages.length + " >>");
    pages.forEach(function (p, i) {
      var n = 3 + i * 3, content = enc.encode("q " + W + " 0 0 " + H + " 0 0 cm /Im0 Do Q");
      obj(n, "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 " + W + " " + H + "] /Resources << /XObject << /Im0 " +
        (n + 2) + " 0 R >> >> /Contents " + (n + 1) + " 0 R >>");
      obj(n + 1, "<< /Length " + content.length + " >>", content);
      obj(n + 2, "<< /Type /XObject /Subtype /Image /Width " + p.w + " /Height " + p.h +
        " /ColorSpace /DeviceRGB /BitsPerComponent 8 /Filter /DCTDecode /Length " + p.bytes.length + " >>", p.bytes);
    });
    var xref = len, lines = ["xref", "0 " + (count + 1), "0000000000 65535 f "];
    for (var n = 1; n <= count; n++) lines.push(("000000000" + offsets[n]).slice(-10) + " 00000 n ");
    push(lines.join("\n") + "\ntrailer\n<< /Size " + (count + 1) + " /Root 1 0 R >>\nstartxref\n" + xref + "\n%%EOF\n");
    return new Blob(parts, { type: "application/pdf" });
  }

  // —— 4. 分享（或下载） ——
  function canShare(f) {
    try { return !!(navigator.canShare && navigator.share && navigator.canShare({ files: [f] })); } catch (e) { return false; }
  }
  function download(f) {
    var a = document.createElement("a");
    a.href = URL.createObjectURL(f); a.download = f.name;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(a.href); }, 60000);
  }

  // 生成 PDF（分享和下载共用；已生成过就直接用）
  async function build() {
    if (file) return file;
    busy = true; setBtn("正在生成…", true);
    if (dlBtn) dlBtn.disabled = true;
    try {
      var pages = await makePdf();
      file = new File([buildPdf(pages)], btn.dataset.filename || (TITLE + ".pdf"), { type: "application/pdf" });
      file.pages = pages.length;
      setBtn(LABEL + "（" + pages.length + " 页）");   // 旁边已有“下载”按钮，分享按钮始终叫“分享”
      return file;
    } catch (e) {
      console.error(e);
      setBtn(LABEL);
      say("生成 PDF 没有成功，请再试一次。");
      return null;
    } finally {
      busy = false; btn.disabled = false;
      if (dlBtn) dlBtn.disabled = false;
    }
  }
  function sizeText(f) { return f.pages + " 页，" + (f.size / 1048576).toFixed(1) + " MB"; }

  btn.addEventListener("click", async function () {
    if (busy) return;
    if (file) {  // 第二下：分享
      if (canShare(file)) {
        try { await navigator.share({ files: [file], title: TITLE }); say("已打开分享。"); }
        catch (e) { if (e && e.name !== "AbortError") { say("分享没有成功，已改为下载。"); download(file); } }
      } else {
        download(file);
        say("这个浏览器不能直接分享文件，PDF 已下载，可以从下载的文件里发送。");
      }
      return;
    }
    var f = await build();
    if (f) say("PDF 已生成（" + sizeText(f) + "），" + (canShare(f) ? "再点一下“分享”选择微信、短信等。" : "这个浏览器不能直接分享文件，请点“下载”保存。"));
  });

  // “下载 PDF”按钮：只保存 PDF 文件，不打开分享面板。
  // 支持“另存为”的浏览器（电脑上的 Chrome / Edge，需 https 或 localhost）先弹出保存位置对话框——必须在点按钮的那一下打开，
  // 所以先选位置、再生成；其他浏览器（手机、Safari、Firefox）走普通下载，保存位置由浏览器决定（Firefox 可设成每次询问）。
  var dlBtn = document.getElementById("download-btn");
  if (dlBtn) dlBtn.addEventListener("click", async function () {
    if (busy) return;
    var name = btn.dataset.filename || (TITLE + ".pdf");
    var handle = null;
    if (window.showSaveFilePicker) {
      try {
        handle = await window.showSaveFilePicker({ suggestedName: name,
          types: [{ description: "PDF 文件", accept: { "application/pdf": [".pdf"] } }] });
      } catch (e) {
        if (e && e.name === "AbortError") { say("已取消下载。"); return; }
        handle = null;   // 浏览器不允许（如在内嵌页里）：改为普通下载
      }
    }
    var f = await build();
    if (!f) return;
    if (handle) {
      try {
        var w = await handle.createWritable();
        await w.write(f); await w.close();
        say("PDF 已保存（" + sizeText(f) + "）。");
        return;
      } catch (e) { console.error(e); }
    }
    download(f);
    say("PDF 已下载（" + sizeText(f) + "）。");
  });

  // 页面内容变了（健康总结页写好了 AI 总结）：丢掉已生成的 PDF，下次点按钮重新生成
  document.addEventListener("share:stale", function () { if (!busy && file) { file = null; setBtn(LABEL); say(""); } });

  // 等字体和图表脚本就绪后画图，再让按钮可用
  function ready() {
    if (!drawCharts()) { say("图表没有载入，PDF 里只有表格。"); }
    else say("");
    btn.disabled = false;
    if (dlBtn) {
      dlBtn.disabled = false;
      if (dlBtn.dataset.auto === "1") {   // 从指标追踪的“下载”进来：不自动下载，提示点按钮选择保存位置
        dlBtn.focus();
        say("点“下载 PDF”，选择保存位置。");
      }
    }
  }
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(ready); else ready();
})();
