/* 项目名称提示（手动录入页、核对页的“修改”框共用）。
   规则与 services/manual.py 的 search_catalog 相同（改规则时两边一起改）。
   页面里要有 <script type="application/json" id="item-catalog">（manual.build_catalog）。
   每组输入框包在 .sg-scope 里：data-sg="name" 名称框、"unit" 单位、"ref" 参考范围、"sample" 标本（可选）、
   "code" 隐藏的项目代码（可选：选中字典项目时填代码，名称改成字典里没有的就清空 = 新建项目）；
   .mr-suggest 提示列表、.mr-typical 常用范围蓝字。用事件委托，HTMX 后插入的表单也能用。 */
(() => {
  "use strict";
  let catalog = null;
  const getCatalog = () => {
    if (catalog) return catalog;
    const el = document.getElementById("item-catalog");
    catalog = el ? JSON.parse(el.textContent) : [];
    return catalog;
  };
  const SEP = /[\s\-_·•.,，。:：;；()\[\]{}【】\/\\'"“”‘’]+/g;  // 与 text_norm._SEPARATORS 相同
  const norm = (s) => (s || "").normalize("NFKC").trim().toLowerCase().replace(SEP, "");
  const search = (query, limit = 8) => {
    const q = norm(query);
    if (!q) return [];
    const hits = [];
    getCatalog().forEach((it, order) => {
      let rank = null, label = "";
      const matched = it.keys.filter(([k]) => k.includes(q));
      if (matched.length) {
        rank = Math.min(...matched.map(([k]) => (k === q ? 0 : k.startsWith(q) ? 1 : 2)));
        if (!norm(it.name).includes(q)) label = matched.map(([, t]) => t).reduce((a, b) => (b.length > a.length ? b : a));
      } else {
        const cat = it.cats.find(([k]) => k.includes(q) || (k.length >= 2 && q.includes(k)));
        if (cat) { rank = 3; label = "类别：" + cat[1]; }
      }
      if (rank !== null) hits.push([rank, order, { ...it, label }]);
    });
    return hits.sort((a, b) => a[0] - b[0] || a[1] - b[1]).slice(0, limit).map((h) => h[2]);
  };
  const exact = (text) => { const q = norm(text); return q && getCatalog().find((it) => it.keys.some(([k]) => k === q)); };
  const parts = (el) => {
    const scope = el.closest(".sg-scope");
    const q = (k) => scope.querySelector('[data-sg="' + k + '"]');
    return { scope, name: q("name"), unit: q("unit"), ref: q("ref"), sample: q("sample"), code: q("code"),
             box: scope.querySelector(".mr-suggest"), typ: scope.querySelector(".mr-typical") };
  };
  const close = (input) => { const { box } = parts(input); box.hidden = true; box.replaceChildren(); input.setAttribute("aria-expanded", "false"); };
  // 蓝字：常用参考范围（data/typical_ranges.csv，标准单位）。只是提示，不自动填进参考范围框 ——
  // 化验单上印的范围才是依据。参考范围框为空时显示；单位为空或就是标准单位时，点一下可以填入。
  const showTypical = (el) => {
    const { scope, typ, ref, unit } = parts(el);
    if (!typ || !ref) return;
    const it = scope._item;
    if (!it || !it.typical || ref.value.trim()) { typ.hidden = true; return; }
    const sameUnit = !unit.value.trim() || !it.unit || norm(unit.value) === norm(it.unit);
    typ.textContent = "常用范围 " + it.typical + (it.unit ? " " + it.unit : "") + (sameUnit ? "，点此填入" : "（单位不同，不能直接填入）");
    typ.disabled = !sameUnit;
    typ.hidden = false;
  };
  const applyDefaults = (input, it) => {
    const { scope, unit, sample, code } = parts(input);
    if (it.unit && unit && unit.classList.contains("rv-unit")) {   // 核对页：单位是自制列表，由页面脚本换成新项目的标准单位
      unit.dispatchEvent(new CustomEvent("unit:set", { detail: it.unit, bubbles: true }));
    } else if (it.unit && unit && !unit.value.trim()) unit.value = it.unit;
    if (sample) sample.value = it.sample;
    if (code) { code.value = it.code; code.dispatchEvent(new CustomEvent("sg:code", { bubbles: true })); }
    scope._item = it;
    showTypical(input);
  };
  const choose = (input, it) => {
    // 匹配上的中文别名（“空腹血糖”）比标准名称更贴近化验单；缩写（ALT）则填标准名称。
    // 核对页（有项目代码框）填标准名称，一眼能看出改成了哪个项目
    const { code } = parts(input);
    const alias = it.label && !it.label.startsWith("类别：") && /[一-鿿]/.test(it.label);
    input.value = !code && alias ? it.label : it.name;
    applyDefaults(input, it);
    close(input);
  };
  const render = (input) => {
    const { box } = parts(input);
    const found = search(input.value);
    box.replaceChildren(...found.map((it, i) => {
      const li = document.createElement("li");
      li.setAttribute("role", "option");
      li.dataset.i = i;
      const name = document.createElement("strong"); name.textContent = it.name;
      li.append(name);
      if (it.label) { const s = document.createElement("span"); s.textContent = "（" + it.label + "）"; li.append(s); }
      const extra = [it.unit, it.typical ? "常用 " + it.typical : ""].filter(Boolean).join(" · ");
      if (extra) { const u = document.createElement("small"); u.textContent = extra; li.append(u); }
      li._item = it;
      return li;
    }));
    box.hidden = !found.length;
    input.setAttribute("aria-expanded", String(!!found.length));
  };
  const isName = (el) => el && el.matches && el.matches('.sg-scope [data-sg="name"]');

  document.addEventListener("input", (e) => {
    const t = e.target;
    if (isName(t)) {
      const { scope, code } = parts(t);
      scope._item = null;
      if (code) { code.value = ""; code.dispatchEvent(new CustomEvent("sg:code", { bubbles: true })); }  // 改了名称：先当作字典里没有，选中提示或写出完整名称后再填上
      showTypical(t); render(t);
    } else if (t.matches && t.matches('.sg-scope [data-sg="ref"], .sg-scope [data-sg="unit"]')) {
      showTypical(t);
    }
  });
  document.addEventListener("click", (e) => {
    const b = e.target.closest(".sg-scope .mr-typical");
    if (!b || b.disabled) return;
    const { scope, ref, unit } = parts(b);
    ref.value = scope._item.typical;
    if (!unit.value.trim() && scope._item.unit) unit.value = scope._item.unit;
    showTypical(b);
  });
  document.addEventListener("mousedown", (e) => {  // mousedown：在输入框失去焦点之前选中
    const li = e.target.closest(".sg-scope .mr-suggest li");
    if (!li) return;
    e.preventDefault();
    choose(parts(li).name, li._item);
  });
  document.addEventListener("keydown", (e) => {
    if (!isName(e.target)) return;
    const { box } = parts(e.target);
    const opts = [...box.children];
    if (box.hidden || !opts.length) return;
    const cur = opts.findIndex((o) => o.getAttribute("aria-selected") === "true");
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const next = (cur + (e.key === "ArrowDown" ? 1 : -1) + opts.length) % opts.length;
      opts.forEach((o, i) => o.setAttribute("aria-selected", String(i === next)));
    } else if (e.key === "Enter" && cur >= 0) {
      e.preventDefault(); choose(e.target, opts[cur]._item);
    } else if (e.key === "Escape") { close(e.target); }
  });
  document.addEventListener("focusout", (e) => {
    if (!isName(e.target)) return;
    const input = e.target;
    setTimeout(() => {
      close(input);
      const it = exact(input.value);  // 直接写了字典里的名称或别名，也带出默认单位、标本和项目代码
      if (it) applyDefaults(input, it);
    }, 150);
  });
  // 已有名称的（修改已录入的内容、打开修改框）：显示蓝字（不改单位和标本）
  const init = (root) => {
    (root || document).querySelectorAll('.sg-scope [data-sg="name"]').forEach((input) => {
      const scope = parts(input).scope;
      // 核对页“修改为”留空时，按当前项目（data-current）显示常用范围
      const it = exact(input.value) || (!input.value.trim() && scope.dataset.current
        ? getCatalog().find((x) => x.code === scope.dataset.current) : null);
      if (it) { scope._item = it; showTypical(input); }
    });
  };
  document.addEventListener("DOMContentLoaded", () => init());
  document.addEventListener("htmx:afterSettle", (e) => init(e.target));
  if (document.readyState !== "loading") init();
})();
