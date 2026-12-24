// 收藏星标：切换后，同一页上同一指标的其他星标跟着改（接口发出 HX-Trigger: fav:changed）。
(function () {
  document.addEventListener("fav:changed", function (e) {
    var d = e.detail || {};
    document.querySelectorAll(".fav-form").forEach(function (f) {
      if (f.getAttribute("data-fav-code") !== d.code) return;
      var b = f.querySelector(".fav-btn");
      if (!b) return;
      var word = d.on ? "取消收藏" : "收藏";
      b.classList.toggle("is-on", !!d.on);
      b.setAttribute("aria-pressed", d.on ? "true" : "false");
      b.setAttribute("aria-label", word + (b.getAttribute("data-fav-name") || ""));
      b.setAttribute("title", word);
      var t = b.querySelector(".fav-text");
      if (t) t.textContent = d.on ? "已收藏" : "收藏";
    });
  });
})();
