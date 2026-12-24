/* 登录 / 注册后的欢迎特效（2026-11-16）。
   routers/auth.py 登录成功时设一个 60 秒的 cookie mt_welcome（back = 登录，new = 注册）；
   这里读到就马上删掉（只播一次），在页面上盖一层：标志弹出 + “欢迎回来，用户名” + 飘落的彩片（本地 canvas）。
   约 2.4 秒自动淡出，点一下或按 Esc 立即关闭；系统设了“减少动态效果”时只显示文字。
   彩片只用青绿、薄荷、淡金，不用红 / 蓝（红蓝表示偏高 / 偏低）。 */
(function () {
  "use strict";
  var m = /(?:^|;\s*)mt_welcome=(back|new)/.exec(document.cookie);
  if (!m) return;
  document.cookie = "mt_welcome=; Max-Age=0; path=/; SameSite=Lax";
  var kind = m[1];

  function start() {
    var name = document.body.dataset.user || "";
    var reduce = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    var box = document.createElement("div");
    box.className = "wl-burst" + (reduce ? " is-calm" : "");
    box.setAttribute("role", "status");
    var title = (kind === "new" ? "欢迎加入" : "欢迎回来") + (name ? "，" + name : "");
    var sub = kind === "new" ? "很高兴认识你！" : "今天也照顾好自己和家人";
    box.innerHTML =
      '<canvas aria-hidden="true"></canvas>' +
      '<div class="wl-burst-card"><span class="brand-logo wl-burst-logo" aria-hidden="true">' +
      '<svg viewBox="0 0 24 24"><path d="M3 12h4l2.5-6 4 12 2.5-6H21"/></svg></span>' +
      '<p class="wl-burst-title"></p><p class="wl-burst-sub"></p></div>';
    box.querySelector(".wl-burst-title").textContent = title;  // 用户名用 textContent，不拼 HTML
    box.querySelector(".wl-burst-sub").textContent = sub;
    document.body.appendChild(box);

    var closed = false, raf = 0;
    function close() {
      if (closed) return;
      closed = true;
      box.classList.add("is-out");
      document.removeEventListener("keydown", onKey);
      setTimeout(function () { cancelAnimationFrame(raf); box.remove(); }, 450);
    }
    function onKey(e) { if (e.key === "Escape") close(); }
    box.addEventListener("click", close);
    document.addEventListener("keydown", onKey);
    setTimeout(close, reduce ? 1600 : 2400);
    if (!reduce) confetti(box.querySelector("canvas"));

    function confetti(cv) {
      var dpr = Math.min(window.devicePixelRatio || 1, 2);
      var W = window.innerWidth, H = window.innerHeight;
      cv.width = W * dpr; cv.height = H * dpr;
      var ctx = cv.getContext("2d");
      ctx.scale(dpr, dpr);
      var colors = ["#0F766E", "#14A394", "#2DD4BF", "#99F6E4", "#F5C451", "#FDE68A"];
      var n = Math.round(Math.min(140, W / 6)), ps = [];
      for (var i = 0; i < n; i++) {
        var fromLeft = i % 2 === 0;  // 从左右两侧下方往上喷
        ps.push({
          x: fromLeft ? W * 0.1 : W * 0.9, y: H * 0.75,
          vx: (fromLeft ? 1 : -1) * (2 + Math.random() * 6), vy: -(8 + Math.random() * 9),
          w: 6 + Math.random() * 6, h: 4 + Math.random() * 6, r: Math.random() * 6.3, vr: (Math.random() - 0.5) * 0.3,
          c: colors[i % colors.length], round: Math.random() < 0.3,
        });
      }
      var t0 = performance.now();
      (function step(now) {
        var t = (now - t0) / 1000;
        ctx.clearRect(0, 0, W, H);
        ps.forEach(function (p) {
          p.vy += 0.32; p.vx *= 0.99; p.x += p.vx; p.y += p.vy; p.r += p.vr;
          ctx.save();
          ctx.globalAlpha = Math.max(0, 1 - t / 2.4);
          ctx.translate(p.x, p.y); ctx.rotate(p.r); ctx.fillStyle = p.c;
          if (p.round) { ctx.beginPath(); ctx.arc(0, 0, p.w / 2, 0, 6.3); ctx.fill(); }
          else ctx.fillRect(-p.w / 2, -p.h / 2, p.w, p.h * 0.6);
          ctx.restore();
        });
        if (t < 2.4 && !closed) raf = requestAnimationFrame(step);
      })(t0);
    }
  }
  if (document.body) start(); else document.addEventListener("DOMContentLoaded", start);
})();
