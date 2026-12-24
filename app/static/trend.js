/* 第 10 步：趋势折线图（ECharts）。数据由 services/trends.py::numeric_chart 生成，放在图后面的
   <script class="trend-data">。项目说明页一个图；指标追踪页每展开一个指标（HTMX 载入）一个图。
   每个点的参考范围画成竖条三段：高于范围（--high 浅色）、范围内（中性）、低于范围（--low 浅色）。 */
(function () {
  "use strict";
  if (!window.echarts) return;
  var ZONES = ["low", "normal", "high"];
  var DIR_TEXT = { high: "偏高", low: "偏低", abnormal: "异常" };
  var charts = [];

  function css(name) { return getComputedStyle(document.documentElement).getPropertyValue(name).trim(); }
  function alpha(c, a) {
    var m = /^#([0-9a-f]{6})$/i.exec(c);
    if (!m) return c;
    var n = parseInt(m[1], 16);
    return "rgba(" + (n >> 16 & 255) + "," + (n >> 8 & 255) + "," + (n & 255) + "," + a + ")";
  }
  function pad(n) { return n < 10 ? "0" + n : "" + n; }
  function fmtMonth(ms) {  // 日期按 UTC 0 点传来，用 UTC 显示；刻度只写年月，完整日期在悬停提示里
    var d = new Date(ms);
    return d.getUTCFullYear() + "-" + pad(d.getUTCMonth() + 1);
  }
  function mix(c, bg, a) {  // 不透明的混色（底部标记带要盖住网格线）
    var m = /^#([0-9a-f]{6})$/i.exec(c), n = /^#([0-9a-f]{6})$/i.exec(bg);
    if (!m || !n) return bg;
    var x = parseInt(m[1], 16), y = parseInt(n[1], 16);
    return "rgb(" + [16, 8, 0].map(function (s) {
      return Math.round((x >> s & 255) * a + (y >> s & 255) * (1 - a));
    }).join(",") + ")";
  }
  var esc = echarts.format.encodeHTML;

  /* 数值标签防重叠（2026-11-22）：比两边都低的点标签放下面、其余放上面；和前一个点横向太近（同一天，
     或不到一个标签宽）就放另一侧；太靠底的不往下放。imp = 重要程度：最近一次 3，最高/最低 2，
     异常或第一次 1 —— 点画得稍大，ECharts 的 hideOverlap 按点的大小决定谁的标签留下，被藏的悬停时显示。 */
  function labelPlan(points, ymin, ymax, view) {
    var n = points.length, ys = points.map(function (p) { return p.y; });
    var max = Math.max.apply(null, ys), min = Math.min.apply(null, ys);
    var span = (ymax - ymin) || 1, out = [];
    function px(x) { return (x - view.x0) / ((view.x1 - view.x0) || 1) * view.w; }
    function low(y) { return (y - ymin) / span * view.h < view.minPx; }  // 离底边太近（含标记带），下面放不下胶囊
    for (var i = 0; i < n; i++) {
      var y = ys[i], pv = i ? ys[i - 1] : null, nx = i < n - 1 ? ys[i + 1] : null;
      var valley = n > 1 && (pv === null || y < pv) && (nx === null || y <= nx);
      var peak = n > 1 && (pv === null || y > pv) && (nx === null || y >= nx);
      var pos = valley && !low(y) ? "bottom" : "top";
      if (i && out[i - 1].pos === pos && Math.abs(px(points[i].x) - px(points[i - 1].x)) < 30) {
        if (pos === "bottom") pos = "top"; else if (!low(y) && !peak) pos = "bottom";  // 峰值的标签不放到线下面
      }
      var imp = i === n - 1 ? 3 : (y === max || y === min) ? 2 : (points[i].dir !== "none" || i === 0) ? 1 : 0;
      out.push({ pos: pos, imp: imp });
    }
    return out;
  }
  var FLAG = "path://M0,0 L2,0 L2,1 L13,5 L2,9 L2,20 L0,20 Z";  // 旗杆 + 向右的三角旗

  function option(el, data) {
    var c = { ink: css("--ink"), muted: css("--muted"), rule: css("--rule"), accent: css("--accent"),
              high: css("--high"), low: css("--low"), surface: css("--surface") };
    // 参考范围色带：偏高/偏低很淡，正常段浅青绿，上下边缘细虚线（小样 B，2026-11-22 用户选定）
    var fill = { low: alpha(c.low, 0.05), normal: alpha(c.accent, 0.08), high: alpha(c.high, 0.05) };
    var edge = alpha(c.accent, 0.35);
    function color(dir) { return dir === "low" ? c.low : dir === "none" ? c.accent : c.high; }

    // 用药和事件：图底部单独一条窄带里一个标记 + 一条竖虚线（不压在数值点和标签上）。
    // 用药 = 💊，停药 = 💊 上加一道紫色斜杠，其他事件 = 灰蓝小旗（紫/灰蓝不和化验值的红/蓝、正常点的青绿混）
    var ev = { med: css("--event-med") || "#7C3AED", event: css("--event-other") || "#475569" };
    var marks = el.dataset.hideMarks ? [] : (data.marks || []);
    var narrow = el.clientWidth < 600;
    var plotH = Math.max((el.clientHeight || parseInt(el.style.height, 10) || 240) - 60, 80);  // 大约的绘图区高度
    var LANE = 26;  // 标记带高度（像素）
    var laneFrac = marks.length ? Math.min(LANE / plotH, 0.3) : 0;
    var bottom = data.ymin - (data.ymax - data.ymin) * laneFrac / (1 - laneFrac);

    // 手机上点多时默认只显示最近几次，可以拖动、双指缩放看更早的
    var keep = narrow ? 6 : 12;
    var n = data.points.length;
    var zoom = [], zoomStart = data.xmin;
    if (n > keep && !el.dataset.full) {  // 分享 PDF 的图（data-full）显示全部时间
      zoomStart = (data.points[n - keep - 1].x + data.points[n - keep].x) / 2;
      zoom = [
        { type: "inside", filterMode: "none", startValue: zoomStart, endValue: data.xmax },
        { type: "slider", filterMode: "none", startValue: zoomStart, endValue: data.xmax, height: 16, bottom: 4,
          showDetail: false, borderColor: "transparent", backgroundColor: alpha(c.muted, 0.06),
          fillerColor: alpha(c.accent, 0.12), handleStyle: { color: c.surface, borderColor: c.accent },
          moveHandleStyle: { color: alpha(c.accent, 0.35) },
          dataBackground: { lineStyle: { color: alpha(c.accent, 0.4) }, areaStyle: { color: alpha(c.accent, 0.08) } },
          textStyle: { color: c.muted } },
      ];
    }

    var plan = labelPlan(data.points, bottom, data.ymax,
                         { x0: zoomStart, x1: data.xmax, w: Math.max((el.clientWidth || 600) - 50, 100),
                           h: plotH, minPx: 32 + (marks.length ? LANE : 0) });
    var pts = data.points.map(function (p, i) {
      var col = color(p.dir), ab = p.dir !== "none";
      return {
        value: [p.x, p.y], p: p, symbol: "circle", symbolSize: [7, 8, 9, 10][plan[i].imp],
        itemStyle: p.hollow ? { color: c.surface, borderColor: col, borderWidth: 2 }
                            : { color: col, borderColor: c.surface, borderWidth: 1.5,
                                shadowBlur: 3, shadowColor: "rgba(15,40,40,.25)" },
        // 数值胶囊：正常 = 白底青绿边，异常 = 红/蓝实心白字
        label: { position: plan[i].pos, color: ab ? "#fff" : c.ink, backgroundColor: ab ? col : c.surface,
                 borderColor: ab ? col : alpha(c.accent, 0.45) },
      };
    });
    var bands = data.bands.map(function (b) { return [b[0], b[1], b[2], b[3], ZONES.indexOf(b[4])]; });
    function short(k) { var n = k.items[0].name; return n.length > 6 ? n.slice(0, 6) + "…" : n; }
    function dx(k) { return k.pair ? (k.stop ? 9 : -9) : 0; }  // 同一天既有开始又有停药：并排，停药在右
    var events = {
      type: "line", z: 4, data: [], silent: false,
      markLine: { silent: true, symbol: "none", label: { show: false },
        data: marks.map(function (k) {
          return { xAxis: k.x, lineStyle: { color: alpha(ev[k.cls], 0.55), type: "dashed", width: 1 } };
        }) },
      markPoint: {
        data: marks.map(function (k) {
          var col = ev[k.cls];
          if (k.cls === "med") {  // 💊 画成文字；透明的圆只用来接悬停
            return {
              coord: [k.x, bottom], m: k, symbol: "circle", symbolSize: 18, symbolOffset: [dx(k), -10],
              itemStyle: { color: "rgba(0,0,0,0)" },
              label: { show: true, position: [1, 9], align: "left", verticalAlign: "middle", fontSize: 15, color: col,
                       fontFamily: "Segoe UI Emoji, Apple Color Emoji, Noto Color Emoji, sans-serif",
                       formatter: marks.length <= 3 && !k.pair ? "💊{n|" + short(k).replace(/[{}|]/g, "") + "}" : "💊",
                       rich: { n: { fontSize: 10, color: col, padding: [0, 0, 0, 2] } } },
            };
          }
          return {
            coord: [k.x, bottom], m: k, symbol: FLAG, symbolSize: [13, 20], symbolOffset: [6 + dx(k), -10],
            itemStyle: { color: col },
            label: { show: marks.length <= 3, position: "right", distance: 2, fontSize: 10, color: col, formatter: short(k) },
          };
        }),
      },
    };
    // 停药的斜杠：单独一层画在 💊 上面（ECharts 的文字总在自己的图形上面，所以不能和 💊 放在同一个点里）
    var stops = {
      type: "line", z: 5, data: [], silent: true,
      markPoint: { silent: true, label: { show: false },
        data: marks.filter(function (k) { return k.cls === "med" && k.stop; }).map(function (k) {
          return { coord: [k.x, bottom], symbol: "rect", symbolSize: [22, 3], symbolRotate: -45,  // 和 💊 本身的斜向交叉，才看得出是一道杠
                   symbolOffset: [dx(k), -10],
                   itemStyle: { color: ev.med, borderColor: c.surface, borderWidth: 1 } };
        }) },
    };

    // 底部标记带：不透明的浅灰，盖住那一段的网格线
    var lane = {
      type: "custom", silent: true, z: 0, data: marks.length ? [[data.xmin]] : [],
      renderItem: function (params, api) {
        var cs = params.coordSys, top = api.coord([data.xmin, data.ymin])[1];
        return { type: "rect", shape: { x: cs.x, y: top, width: cs.width, height: cs.y + cs.height - top },
                 style: { fill: mix(c.muted, c.surface, 0.05) } };
      },
    };

    return {
      useUTC: true,
      animation: false,
      textStyle: { fontFamily: css("--font") },
      grid: { left: 4, right: 12, top: 26, bottom: zoom.length ? 30 : 4, containLabel: true },
      tooltip: {
        trigger: "item", confine: true,
        backgroundColor: "rgba(255,255,255,.96)", borderWidth: 0, padding: [8, 12], textStyle: { color: c.ink },
        extraCssText: "border-radius:12px;box-shadow:0 6px 20px rgba(5,59,56,.18);",
        formatter: function (it) {
          if (it.componentType === "markPoint" && it.data && it.data.m) {
            var k = it.data.m;
            return esc(k.date) + k.items.map(function (i) {
              return "<br><b style='color:" + ev[i.cls] + "'>" + esc(i.name) + "</b> " + esc(i.text);
            }).join("");
          }
          if (!it.data || !it.data.p) return "";
          var p = it.data.p;
          var dir = DIR_TEXT[p.dir] ? "（" + DIR_TEXT[p.dir] + "）" : "";
          return esc(p.date) + "<br>" + esc(p.hospital) + "<br>结果 <b>" + esc(p.label) + "</b> " + esc(data.unit) + dir +
            "<br>参考范围 " + esc(p.ref || "—") +
            (el.dataset.noclick ? "" : "<br><span style='color:" + c.muted + "'>点击打开检查单</span>");
        },
      },
      xAxis: {
        type: "time", min: data.xmin, max: data.xmax,
        splitNumber: narrow ? 3 : 4,
        axisLine: { onZero: false, lineStyle: { color: alpha(c.muted, 0.35) } }, axisTick: { show: false },
        axisLabel: { color: c.muted, fontSize: 11, hideOverlap: true, formatter: function (v) { return fmtMonth(v); } },
        splitLine: { show: false },
      },
      yAxis: {
        type: "value", min: bottom, max: data.ymax, scale: true,
        splitNumber: 3,
        name: data.unit, nameGap: 8, nameTextStyle: { color: c.muted, fontSize: 11, align: "left" },
        axisLabel: { color: c.muted, fontSize: 11, showMinLabel: false, showMaxLabel: false,
                     formatter: function (v) { return v < data.ymin ? "" : String(+v.toPrecision(6)); } },  // 标记带里不写刻度
        axisLine: { show: false },
        splitLine: { lineStyle: { color: alpha(c.muted, 0.18), type: [2, 4] } },
      },
      dataZoom: zoom,
      series: [
        {
          type: "custom", silent: true, z: 1, data: bands, encode: { x: [0, 1], y: [2, 3] },
          renderItem: function (params, api) {
            var a = api.coord([api.value(0), api.value(3)]);
            var b = api.coord([api.value(1), api.value(2)]);
            var cs = params.coordSys;
            var r = echarts.graphic.clipRectByRect(
              { x: a[0], y: a[1], width: b[0] - a[0], height: b[1] - a[1] },
              { x: cs.x, y: cs.y, width: cs.width, height: cs.height });
            if (!r) return;
            var zone = ZONES[api.value(4)], kids = [{ type: "rect", shape: r, style: { fill: fill[zone] } }];
            if (zone === "normal") {  // 正常段的上下限画细虚线（被裁掉的、在图边缘的不画）
              [[api.value(3), a[1]], [api.value(2), b[1]]].forEach(function (e) {
                if (e[0] > data.ymin && e[0] < data.ymax && e[1] >= cs.y && e[1] <= cs.y + cs.height)
                  kids.push({ type: "line", shape: { x1: r.x, y1: e[1], x2: r.x + r.width, y2: e[1] },
                              style: { stroke: edge, lineDash: [3, 3], lineWidth: 1 } });
              });
            }
            return { type: "group", children: kids };
          },
        },
        {
          type: "line", z: 6, data: pts, cursor: el.dataset.noclick ? "default" : "pointer",  // z 高于用药竖线，胶囊不被线穿过
          lineStyle: { color: "#8FA3A8", width: 1.6 },
          label: { show: true, distance: 7, fontSize: 11, fontWeight: "bold", padding: [2, 5], borderRadius: 8,
                   borderWidth: 1, formatter: function (it) { return it.data.p.label; } },
          labelLayout: { hideOverlap: true },  // 放不下的标签藏起来，悬停时显示（见 labelPlan）
          emphasis: { scale: 1.5, label: { show: true } },
        },
        lane,
        events,
        stops,
      ],
    };
  }

  function draw(c) { c.chart.setOption(option(c.el, c.data), true); }

  function init(root) {
    (root || document).querySelectorAll(".trend-chart:not([data-ready])").forEach(function (el) {
      var src = el.parentNode.querySelector(".trend-data");
      if (!src || !el.clientWidth) return;  // 还没展开（宽度为 0）的不画，展开后再画
      el.setAttribute("data-ready", "1");
      var c = { el: el, data: JSON.parse(src.textContent), chart: echarts.init(el, null, { renderer: "canvas" }) };
      if (!el.dataset.noclick) c.chart.on("click", function (e) {  // 指标追踪页不跳转（表格里有“查看检验单”）
        if (e.seriesType === "line" && e.data && e.data.p) window.location.href = "/reports/" + e.data.p.report_id;
      });
      charts.push(c);
      draw(c);
    });
  }
  function redrawAll() {
    charts = charts.filter(function (c) { return document.body.contains(c.el); });
    charts.forEach(function (c) { c.chart.resize(); draw(c); });
  }

  // 图例里的“显示用药和事件”开关
  document.addEventListener("change", function (e) {
    var box = e.target.closest && e.target.closest(".trend-marks-toggle input");
    if (!box) return;
    var el = box.closest(".trend").querySelector(".trend-chart");
    if (box.checked) delete el.dataset.hideMarks; else el.dataset.hideMarks = "1";
    charts.forEach(function (c) { if (c.el === el) draw(c); });
  });

  window.trendChartOption = option;  // 分享 PDF 页（static/share.js）用同样的配置画静态图
  init();
  document.addEventListener("htmx:afterSettle", function (e) { init(e.target); });
  document.addEventListener("toggle", function (e) { if (e.target.open) init(e.target); }, true);
  var timer;
  window.addEventListener("resize", function () { clearTimeout(timer); timer = setTimeout(redrawAll, 150); });
})();
