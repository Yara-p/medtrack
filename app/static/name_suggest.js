/* 简单的输入提示（用药记录：药名、停药原因）。<input data-suggest="列表id">，列表放在
   <script type="application/json" id="列表id">["…", …]</script>。不用 <datalist>（iOS 上不好用）。
   规则：空 → 显示全部（最多 8 个）；有字 → 开头匹配在前，其次包含；忽略大小写。 */
(function () {
  "use strict";
  var MAX = 8;

  function list(id) {
    var el = document.getElementById(id);
    try { return el ? JSON.parse(el.textContent) : []; } catch (e) { return []; }
  }

  function setup(input) {
    var words = list(input.dataset.suggest);
    if (!words.length) return;
    var wrap = input.parentNode, ul = document.createElement("ul"), active = -1, shown = [];
    ul.className = "mr-suggest";
    ul.setAttribute("role", "listbox");
    ul.hidden = true;
    wrap.style.position = "relative";
    wrap.appendChild(ul);
    input.setAttribute("aria-autocomplete", "list");

    function close() { ul.hidden = true; active = -1; }
    function pick(w) { input.value = w; close(); }
    function render() {
      var t = input.value.trim().toLowerCase();
      var pre = [], mid = [];
      words.forEach(function (w) {
        var k = w.toLowerCase();
        if (k === t) return;
        if (!t || k.indexOf(t) === 0) pre.push(w); else if (k.indexOf(t) > 0) mid.push(w);
      });
      shown = pre.concat(mid).slice(0, MAX);
      ul.innerHTML = "";
      shown.forEach(function (w, i) {
        var li = document.createElement("li");
        li.setAttribute("role", "option");
        li.textContent = w;
        li.addEventListener("mousedown", function (e) { e.preventDefault(); pick(w); });
        ul.appendChild(li);
      });
      active = -1;
      ul.hidden = !shown.length;
    }
    input.addEventListener("focus", render);
    input.addEventListener("input", render);
    input.addEventListener("blur", close);
    input.addEventListener("keydown", function (e) {
      if (ul.hidden) return;
      if (e.key === "ArrowDown" || e.key === "ArrowUp") {
        e.preventDefault();
        active = (active + (e.key === "ArrowDown" ? 1 : shown.length - 1)) % shown.length;
        Array.prototype.forEach.call(ul.children, function (li, i) { li.setAttribute("aria-selected", i === active); });
      } else if (e.key === "Enter" && active >= 0) {
        e.preventDefault(); pick(shown[active]);
      } else if (e.key === "Escape") { close(); }
    });
  }

  function init(root) { (root || document).querySelectorAll("input[data-suggest]:not([data-sg-ready])").forEach(function (i) {
    i.setAttribute("data-sg-ready", "1"); setup(i);
  }); }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", function () { init(); });
  else init();
  document.addEventListener("htmx:afterSettle", function (e) { init(e.target); });
})();
