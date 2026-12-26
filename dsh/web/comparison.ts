import { el, svgEl } from "./dom.js";
import { fixed } from "./format.js";
import { api } from "./io.js";
import { hasComparableTrend, type WatchItem } from "./types.js";

interface Comparison {
  dates: string[];
  series: Record<string, number[]>;
  correlations: { symbols: [string, string]; correlation: number | null; samples: number }[];
}

const palette = ["var(--accent)", "#dc8626", "#0a9a99", "#a567d8", "#ce4f88", "#8e9c32"];

function trendChart({ dates, series }: Comparison, symbols: string[]) {
  const panel = el("div", "comparison-lines");
  const last = dates.length - 1;
  const values = Object.values(series).flat();
  const min = Math.min(...values), max = Math.max(...values);
  const x = (i: number) => 52 + 410 * i / last;
  const y = (value: number) => max === min ? 79 : 144 - 130 * (value - min) / (max - min);
  const svg = svgEl("svg", { viewBox: "0 0 472 160", role: "img", "aria-label": "按共同日期对齐的归一化走势" });
  for (const value of new Set([max, 100, min])) {
    if (value !== 100 && Math.abs(y(value) - y(100)) < 15) continue;
    svg.append(svgEl("line", { x1: x(0), x2: x(last), y1: y(value), y2: y(value), stroke: "var(--border)", "stroke-dasharray": value === 100 ? "4 3" : "none" }));
    const label = svgEl("text", { x: 45, y: y(value) + 4, "text-anchor": "end", fill: "var(--muted)" });
    label.textContent = fixed(value, 1);
    svg.append(label);
  }
  const legend = el("div", "comparison-legend");
  const day = el("span", "", dates[last]);
  legend.append(day);
  const labels = symbols.map((symbol, i) => {
    const line = svgEl("polyline", {
      fill: "none", stroke: palette[i], "stroke-width": 2, "stroke-linejoin": "round",
      points: series[symbol].map((v, j) => `${x(j)},${y(v)}`).join(" "),
    });
    svg.append(line);
    const key = el("span");
    key.style.setProperty("--line-color", palette[i]);
    legend.append(key);
    return key;
  });
  const cursor = svgEl("line", { y1: 8, y2: 150, stroke: "var(--muted)", opacity: .4 });
  svg.append(cursor);
  function inspect(index: number) {
    day.textContent = dates[index];
    cursor.setAttribute("x1", String(x(index)));
    cursor.setAttribute("x2", String(x(index)));
    labels.forEach((key, i) => { key.textContent = `${symbols[i]} ${fixed(series[symbols[i]][index], 2)}`; });
  }
  inspect(last);
  svg.addEventListener("pointermove", event => {
    const box = svg.getBoundingClientRect();
    const point = (event.clientX - box.left) / box.width * 472;
    inspect(Math.min(last, Math.max(0, Math.round((point - x(0)) / (x(last) - x(0)) * last))));
  });
  svg.addEventListener("pointerleave", () => inspect(last));
  panel.append(el("strong", "", "归一化走势 · 首日 = 100"), svg, legend);
  return panel;
}

function heatmap({ correlations }: Comparison, symbols: string[]) {
  const panel = el("div", "comparison-heat");
  const matrix = el("table");
  matrix.setAttribute("aria-label", "共同区间收益率的 Pearson 相关系数");
  const header = el("tr");
  header.append(el("th"), ...symbols.map(s => el("th", "", s)));
  matrix.append(header);
  for (const a of symbols) {
    const row = el("tr");
    row.append(el("th", "", a));
    for (const b of symbols) {
      const pair = a === b ? undefined : correlations.find(p => p.symbols.includes(a) && p.symbols.includes(b));
      const r = pair?.correlation;
      const cell = el("td", "", a === b ? "·" : r == null ? "—" : fixed(r, 2));
      if (r != null) {
        cell.style.background = `color-mix(in srgb, var(--${r < 0 ? "down-fill" : "up-fill"}) ${Math.abs(r) * 36}%, var(--surface))`;
      }
      if (pair) cell.title = `${a} / ${b} · ${pair.samples} 个收益区间`;
      row.append(cell);
    }
    matrix.append(row);
  }
  const high = correlations.filter(p => p.correlation !== null && p.correlation >= .8);
  const samples = correlations[0].samples;
  const scroll = el("div", "comparison-matrix");
  scroll.append(matrix);
  panel.append(
    el("strong", "", `收益率相关性 · ${samples} 个收益区间`),
    scroll,
    el("div", "comparison-note", "红正绿负 · 少于 3 个区间或收益恒定时显示 —"),
  );
  if (samples < 10) panel.append(el("div", "comparison-note", "样本较少，相关系数可能不稳定"));
  if (high.length) panel.append(el("div", "", "高相关 ≥ 0.80 · " + high.map(p => p.symbols.join(" / ")).join("、")));
  return panel;
}

// Quotes update more frequently than the underlying daily histories.
let cached: { key: string; panel: HTMLElement } | undefined;
export function comparisonPanel(items: WatchItem[]) {
  const symbols = items.map(i => i.symbol);
  if (items.length > palette.length) return el("div", "comparison-note", "图表最多同时展示 6 只标的");
  const missing = items.filter(i => !hasComparableTrend(i));
  if (missing.length) return el("div", "comparison-note", missing.map(i => i.symbol).join("、") + " 暂无可比走势");
  const key = JSON.stringify(items.map(i => [i.symbol, i.trend]));
  if (key === cached?.key) return cached.panel;
  const panel = el("section", "comparison-charts");
  cached = { key, panel };
  const query = new URLSearchParams();
  for (const symbol of symbols) query.append("symbol", symbol);
  async function load() {
    panel.replaceChildren(el("span", "comparison-note", "正在对齐交易日期…"));
    try {
      const data = await api<Comparison>("./api/comparison?" + query);
      const days = data.dates;
      if (days.length < 2) {
        panel.replaceChildren(el("span", "comparison-note", "共同日期不足两天，无法对比"));
        return;
      }
      panel.replaceChildren(
        el("div", "comparison-note", `${days[0]} 至 ${days[days.length - 1]} · 近 30 条记录按日期对齐，覆盖 ${days.length} 天 · 本币收盘价或单位净值，未换汇，跨市场收盘时间可能不同`),
        trendChart(data, symbols), heatmap(data, symbols),
      );
    } catch (e) {
      const retry = el("button", "detail-btn", "重试");
      retry.type = "button";
      retry.addEventListener("click", load);
      panel.replaceChildren(el("span", "comparison-note", (e as Error).message), retry);
    }
  }
  void load();
  return panel;
}
