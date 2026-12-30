import { $, el, svgEl } from "./dom.js";
import { dir, fixed, fmtPct, num, periodChange, shortDate } from "./format.js";
import type { TrendRow } from "./types.js";

let sparkSeq = 0;
let activeSpark: { svg: SVGSVGElement; hide: () => void } | null = null;
const sparkCache = new Map<string, { sig: string; svg: SVGSVGElement }>();

export function spark(rows: TrendRow[] | null | undefined, width: number, height: number, digits = 2, isNav = false): SVGSVGElement | null {
  const points = Array.isArray(rows)
    ? rows.map(row => ({ date: row.date, close: num(row.close) })).filter((row): row is { date: string; close: number } => row.close !== null && row.close > 0)
    : [];
  if (points.length < 2) return null;
  const pad = 2;
  const closes = points.map(row => row.close);
  const first = closes[0];
  const last = closes[closes.length - 1];
  const min = Math.min(...closes);
  const max = Math.max(...closes);
  const range = max - min || 1;
  const xs = points.map((_, index) => pad + index / (points.length - 1) * (width - pad * 2));
  const ys = closes.map(close => pad + (max - close) / range * (height - pad * 2));
  const line = xs.map((x, index) => `${index ? "L" : "M"}${x.toFixed(1)},${ys[index].toFixed(1)}`).join("");
  const gradId = `sg-${++sparkSeq}`;
  const svg = svgEl("svg", { class: `spark ${dir(last - first)}`, width, height, viewBox: `0 0 ${width} ${height}`, role: "img" });
  svg.setAttribute("aria-label", `近 ${points.length} 个${isNav ? "净值日" : "交易日"}走势，区间 ${fmtPct(periodChange(points))}`);
  const defs = svgEl("defs");
  const grad = svgEl("linearGradient", { id: gradId, x1: 0, y1: 0, x2: 0, y2: 1 });
  grad.append(
    svgEl("stop", { offset: "0%", "stop-color": "currentColor", "stop-opacity": 0.2 }),
    svgEl("stop", { offset: "100%", "stop-color": "currentColor", "stop-opacity": 0 }),
  );
  defs.append(grad);
  svg.append(
    defs,
    svgEl("line", { class: "base", x1: pad, x2: width - pad, y1: ys[0], y2: ys[0] }),
    svgEl("path", { class: "area", fill: `url(#${gradId})`, d: `${line}L${xs[xs.length - 1].toFixed(1)},${height}L${xs[0].toFixed(1)},${height}Z` }),
    svgEl("path", { class: "line", d: line }),
    svgEl("circle", { class: "end", cx: xs[xs.length - 1], cy: ys[ys.length - 1], r: 2 }),
  );
  let guide: SVGLineElement | null = null;
  let dot: SVGCircleElement | null = null;
  const tip = $("tip");
  const hideTip = () => {
    if (activeSpark?.svg === svg) {
      tip.hidden = true;
      activeSpark = null;
    }
    guide?.remove();
    dot?.remove();
    guide = null;
    dot = null;
  };
  const hover = { svg, hide: hideTip };
  svg.addEventListener("pointermove", event => {
    const box = svg.getBoundingClientRect();
    const x = (event.clientX - box.left) / box.width * width;
    let index = 0;
    for (let i = 1; i < xs.length; i++) if (Math.abs(xs[i] - x) < Math.abs(xs[index] - x)) index = i;
    if (!guide || !dot) {
      guide = svgEl("line", { class: "guide", y1: 0, y2: height });
      dot = svgEl("circle", { class: "hover-dot", r: 2.6 });
      svg.append(guide, dot);
    }
    guide.setAttribute("x1", String(xs[index]));
    guide.setAttribute("x2", String(xs[index]));
    dot.setAttribute("cx", String(xs[index]));
    dot.setAttribute("cy", String(ys[index]));
    const change = (closes[index] / first - 1) * 100;
    tip.replaceChildren(
      document.createTextNode(`${shortDate(points[index].date)}  ${isNav ? "单位净值" : "收"} `),
      el("b", "", fixed(closes[index], digits)),
      document.createTextNode("  "),
      el("span", "", `较首日 ${fmtPct(change)}`),
    );
    activeSpark = hover;
    tip.hidden = false;
    const left = Math.min(window.innerWidth - tip.offsetWidth - 8, Math.max(8, event.clientX - tip.offsetWidth / 2));
    const above = box.top - tip.offsetHeight - 8;
    const top = above >= 8 ? above : (box.bottom ?? box.top + height) + 8;
    tip.style.left = `${left}px`;
    tip.style.top = `${Math.max(8, top)}px`;
  });
  svg.addEventListener("pointerleave", hideTip);
  svg.addEventListener("pointercancel", hideTip);
  return svg;
}

export function sparkCached(key: string, rows: TrendRow[] | null | undefined, width: number, height: number, digits = 2, isNav = false): SVGSVGElement | null {
  if (!Array.isArray(rows) || rows.length < 2) {
    sparkCache.delete(key);
    return null;
  }
  const sig = `${width}x${height}:${digits}:${isNav ? 1 : 0}:${rows.length}:${rows[0]?.date}:${rows[0]?.close}:${rows[rows.length - 1]?.date}:${rows[rows.length - 1]?.close}`;
  const cached = sparkCache.get(key);
  if (cached && cached.sig === sig) return cached.svg;
  const svg = spark(rows, width, height, digits, isNav);
  if (svg) sparkCache.set(key, { sig, svg });
  else sparkCache.delete(key);
  return svg;
}

export function pruneSparkCache(prefix: string, keep?: ReadonlySet<string>): void {
  for (const key of sparkCache.keys()) {
    if (key.startsWith(prefix) && (!keep || !keep.has(key))) sparkCache.delete(key);
  }
}

export function clearDetachedSparkTip(): void {
  if (activeSpark && !document.documentElement.contains?.(activeSpark.svg)) {
    activeSpark.hide();
  }
}
