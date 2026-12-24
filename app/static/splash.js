/* 开场动画（2026-11-21）：“健康足迹之路”。base.html 的 <head> 小脚本决定这次要不要播
   （浏览器会话里第一次打开 / 或 /welcome），要播就给 <html> 加上 class="splash"。
   先浮出“医迹”和标语（CSS），这里沿着路一个个放下脚印（左右交替），然后点亮检查点和终点的医迹标志；约 3 秒后去关于页
   （本来就在关于页就直接淡出）。点一下或按任意键立即跳过。 */
(function () {
  "use strict";
  var root = document.documentElement;
  if (!root.classList.contains("splash")) return;
  var screen = document.querySelector(".splash-screen");
  var road = screen && screen.querySelector(".sp-path");
  if (!road) { root.classList.remove("splash"); return; }

  // 脚印：沿路径等距取点，按切线方向旋转，左右脚交替偏到路的两侧
  var feet = screen.querySelector(".sp-feet");
  var NS = "http://www.w3.org/2000/svg";
  var len = road.getTotalLength(), n = 14, step = len / (n + 1);
  for (var i = 1; i <= n; i++) {
    var at = step * i, p = road.getPointAtLength(at), q = road.getPointAtLength(Math.min(len, at + 1));
    var ang = Math.atan2(q.y - p.y, q.x - p.x), side = i % 2 ? 1 : -1;
    var x = p.x - Math.sin(ang) * 7 * side, y = p.y + Math.cos(ang) * 7 * side;
    var f = document.createElementNS(NS, "ellipse");
    f.setAttribute("cx", x.toFixed(1)); f.setAttribute("cy", y.toFixed(1));
    f.setAttribute("rx", "5.5"); f.setAttribute("ry", "3.4");
    f.setAttribute("transform", "rotate(" + (ang * 180 / Math.PI).toFixed(0) + " " + x.toFixed(1) + " " + y.toFixed(1) + ")");
    f.setAttribute("class", "sp-foot");
    f.style.setProperty("--d", (1 + 0.07 * i).toFixed(2) + "s");
    feet.appendChild(f);
  }
  screen.classList.add("is-go");

  var done = false;
  function finish() {
    if (done) return;
    done = true;
    if (location.pathname !== "/welcome") { location.replace("/welcome"); return; }
    screen.classList.add("is-out");
    setTimeout(function () { root.classList.remove("splash"); }, 400);
  }
  setTimeout(finish, 3000);
  screen.addEventListener("click", finish);
  document.addEventListener("keydown", finish, { once: true });
})();
