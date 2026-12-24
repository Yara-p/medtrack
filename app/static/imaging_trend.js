/* 影像检查前后对比页的趋势图（imaging_site.html）：每个 .im-chart[data-chart] 一张 ECharts 折线 / 阶梯图。
   每个点标出数值；有正常范围的画虚线参考线；点一个点打开那份检查单。颜色取 CSS 变量（--accent，参考线 --muted）。 */
(() => {
  const css = (name, fallback) => getComputedStyle(document.documentElement).getPropertyValue(name).trim() || fallback;
  const draw = (el) => {
    if (el.dataset.drawn || !el.clientWidth || !window.echarts) return;
    el.dataset.drawn = "1";
    const c = JSON.parse(el.dataset.chart);
    const accent = css("--accent", "#0F766E"), muted = css("--muted", "#5F6F76"), ink = css("--ink", "#1F2D33");
    const day = (d) => Date.UTC(+d.slice(0, 4), +d.slice(5, 7) - 1, +d.slice(8, 10));
    const high = css("--high", "#C62828"), low = css("--low", "#1D4ED8");
    const one = c.points.length === 1;  // 只有一次：用类别轴（时间轴两边会挤满日期）
    const color = (v) => (c.normal_high !== null && v >= c.normal_high ? high : c.normal_low !== null && v < c.normal_low ? low : accent);
    const data = c.points.map((p) => ({ value: one ? p.v : [day(p.d), p.v], label: p.label, url: p.url, title: p.title, d: p.d,
                                        itemStyle: { color: color(p.v), borderColor: color(p.v) } }));
    const lines = [];
    if (c.normal_high !== null) lines.push({ yAxis: c.normal_high, name: "参考上限" });
    if (c.normal_low !== null) lines.push({ yAxis: c.normal_low, name: "参考下限" });
    const vals = c.points.map((p) => p.v).concat(lines.map((l) => l.yAxis));
    let lo = Math.min(...vals), hi = Math.max(...vals);
    const pad = (hi - lo) * 0.2 || Math.abs(hi) * 0.2 || 1;
    const chart = echarts.init(el);
    chart.setOption({
      useUTC: true,
      grid: { left: 44, right: 18, top: 24, bottom: 30 },
      tooltip: { trigger: "item", formatter: (p) => `${p.data.d}<br>${p.data.title || ""}<br><b>${p.data.label}${c.unit && c.unit !== "类" ? " " + c.unit : ""}</b>` },
      xAxis: one ? { type: "category", data: [c.points[0].d], axisLabel: { fontSize: 11, color: muted }, axisTick: { show: false } }
                 : { type: "time", splitNumber: 3, axisLabel: { fontSize: 11, color: muted, formatter: "{yyyy}-{MM}", hideOverlap: true },
                     axisTick: { show: false } },
      yAxis: { type: "value", min: Math.floor((lo - pad) * 10) / 10, max: Math.ceil((hi + pad) * 10) / 10, splitNumber: 3,
               axisLabel: { fontSize: 11, color: muted }, splitLine: { lineStyle: { type: "dashed" } } },
      series: [{
        type: "line", step: c.step ? "end" : false, data, symbolSize: 9, itemStyle: { color: accent }, lineStyle: { color: accent, width: 2 },
        label: { show: true, position: "top", fontSize: 11, color: ink, formatter: (p) => p.data.label },
        markLine: lines.length ? { symbol: "none", silent: true, label: { show: false },
                                   lineStyle: { color: muted, type: "dashed" }, data: lines } : undefined,
      }],
    });
    chart.on("click", (p) => { if (p.data && p.data.url) location.href = p.data.url; });
    window.addEventListener("resize", () => chart.resize());
  };
  const all = () => document.querySelectorAll(".im-chart[data-chart]").forEach(draw);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", all); else all();
  window.addEventListener("load", all);
})();
