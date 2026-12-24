/* 危险操作的确认框（2026-11-16，替代浏览器自带的 confirm()：那个不能改样式）。
   用法：<form data-danger="删除这份检查单？" data-danger-note="已上传的结果会一起删除。">
   提交时先弹红框：第一步写 data-danger（+ 小字 note），第二步“删除后不能恢复”，两次都点删除才真正提交。
   取消、按 Esc、点框外都不删除。
   可选 data-danger-ok / data-danger-final / data-danger-final-ok 改按钮和第二步的文字（合并指标用）。 */
(function () {
  "use strict";
  var dlg, form, step;

  function build() {
    dlg = document.createElement("dialog");
    dlg.className = "danger-dialog";
    dlg.setAttribute("aria-labelledby", "danger-title");
    dlg.innerHTML =
      '<div class="danger-box">' +
      '<span class="danger-icon" aria-hidden="true"><svg viewBox="0 0 24 24"><path d="M12 3 2 20h20zM12 10v4.5M12 17.5h.01"/></svg></span>' +
      '<p class="danger-title" id="danger-title"></p><p class="danger-note"></p>' +
      '<div class="danger-actions"><button type="button" class="btn-secondary" data-act="cancel">取消</button>' +
      '<button type="button" class="btn-danger" data-act="ok"></button></div></div>';
    document.body.appendChild(dlg);
    dlg.addEventListener("click", function (e) {
      var act = e.target.closest("[data-act]");
      if (e.target === dlg || (act && act.dataset.act === "cancel")) { dlg.close(); return; }
      if (!act) return;
      if (step === 1) { show(2); return; }
      dlg.close();
      form.submit();  // 不再触发 submit 事件，不会再弹框
    });
  }

  function show(n) {
    step = n;
    var title = dlg.querySelector(".danger-title"), note = dlg.querySelector(".danger-note"), ok = dlg.querySelector("[data-act=ok]");
    if (n === 1) {
      title.textContent = form.dataset.danger;
      note.textContent = form.dataset.dangerNote || "";
      ok.textContent = form.dataset.dangerOk || "删除";
    } else {
      title.textContent = form.dataset.dangerFinal || "删除后不能恢复，确定吗？";
      note.textContent = "";
      ok.textContent = form.dataset.dangerFinalOk || "确认删除";
    }
    note.hidden = !note.textContent;
    dlg.classList.toggle("is-final", n === 2);
    if (!dlg.open) dlg.showModal();
    dlg.querySelector("[data-act=cancel]").focus();  // 默认焦点在“取消”，按回车不会误删
  }

  document.addEventListener("submit", function (e) {
    var f = e.target.closest("form[data-danger]");
    if (!f) return;
    if (typeof HTMLDialogElement !== "function") {  // 不支持 <dialog> 的旧浏览器：退回浏览器自带的两次确认
      if (!confirm(f.dataset.danger) || !confirm(f.dataset.dangerFinal || "删除后不能恢复，确定吗？")) e.preventDefault();
      return;
    }
    e.preventDefault();
    if (!dlg) build();
    form = f;
    show(1);
  });
})();
