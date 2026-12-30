import { el, svgEl } from "./dom.js";

export function table(headers: string[], rows: string[][]) {
  const wrap = el("div", "research-scroll");
  const grid = el("table", "research-grid");
  for (const [index, values] of [headers, ...rows].entries()) {
    const tr = el("tr");
    for (const [i, text] of values.entries()) {
      const cell = el(index && i ? "td" : "th", "", text);
      if (text === "—") cell.className = "missing";
      tr.append(cell);
    }
    grid.append(tr);
  }
  wrap.append(grid);
  return wrap;
}

export function legendButton(label: string, color: string, line: SVGElement, count: number) {
  const key = el("button", "series-key", label);
  key.type = "button";
  key.style.setProperty("--series", color);
  key.setAttribute("aria-pressed", "true");
  if (count === 1) key.disabled = true;
  key.onclick = () => {
    const visible = key.getAttribute("aria-pressed") !== "true";
    key.setAttribute("aria-pressed", String(visible));
    line.style.display = visible ? "" : "none";
  };
  return key;
}

export function inspectSeries(svg: SVGSVGElement, length: number, start: number, end: number,
  top: number, bottom: number, describe: (index: number) => void) {
  if (!length) return;
  const cursor = svgEl("line", { y1: top, y2: bottom, stroke: "var(--muted)", "stroke-dasharray": "3 3", "pointer-events": "none" });
  svg.append(cursor);
  svg.setAttribute("tabindex", "0");
  let current = length - 1;
  const select = (index: number, active = true) => {
    current = Math.max(0, Math.min(length - 1, index));
    const x = start + (end - start) * current / Math.max(length - 1, 1);
    cursor.setAttribute("x1", String(x));
    cursor.setAttribute("x2", String(x));
    cursor.style.opacity = active ? ".65" : "0";
    describe(current);
  };
  select(current, false);
  svg.addEventListener("pointermove", event => {
    const box = svg.getBoundingClientRect();
    const x = (event.clientX - box.left) / box.width * svg.viewBox.baseVal.width;
    select(Math.round((x - start) / (end - start || 1) * (length - 1)));
  });
  svg.addEventListener("pointerleave", () => select(length - 1, false));
  svg.addEventListener("blur", () => select(length - 1, false));
  svg.addEventListener("keydown", e => {
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    e.preventDefault();
    select(current + (e.key === "ArrowLeft" ? -1 : 1));
  });
}

// Move the live chart so zoom preserves its handlers and unique SVG ids.
export function chartTools(chart: HTMLElement, label: string, makeTable?: () => HTMLElement, showTable = false) {
  const tools = el("div", "chart-tools");
  const zoom = el("button", "chart-action", "放大");
  zoom.type = "button";
  zoom.setAttribute("aria-label", "放大" + label);
  let dialog: HTMLDialogElement | null = null;
  let grid: HTMLElement | undefined;
  let scroll = 0;
  const rememberScroll = () => { scroll = grid?.scrollTop ?? 0; };
  zoom.onclick = () => {
    rememberScroll();
    if (dialog) { dialog.close(); return; }
    dialog = el("dialog", "fin-dialog chart-dialog");
    dialog.setAttribute("aria-label", label);
    const slot = el("div");
    chart.replaceWith(slot);
    dialog.append(chart);
    zoom.textContent = "关闭";
    zoom.setAttribute("aria-label", "关闭放大视图");
    dialog.onkeydown = event => { if (event.key === "Escape") event.stopPropagation(); };
    dialog.oncancel = rememberScroll;
    dialog.onclose = () => {
      slot.replaceWith(chart);
      if (grid) grid.scrollTop = scroll;
      dialog?.remove();
      dialog = null;
      zoom.textContent = "放大";
      zoom.setAttribute("aria-label", "放大" + label);
      zoom.focus();
    };
    (slot.closest(".fin-page") ?? document.body).append(dialog);
    dialog.showModal();
    if (grid) grid.scrollTop = scroll;
    zoom.focus();
  };
  if (makeTable) {
    const toggle = el("button", "chart-action", "数据表");
    toggle.type = "button";
    toggle.setAttribute("aria-expanded", "false");
    const toggleTable = () => {
      if (!grid) {
        grid = makeTable();
        grid.hidden = true;
        chart.append(grid);
      }
      grid.hidden = !grid.hidden;
      toggle.setAttribute("aria-expanded", String(!grid.hidden));
      toggle.textContent = grid.hidden ? "数据表" : "收起表格";
    };
    toggle.onclick = toggleTable;
    if (showTable) toggleTable();
    tools.append(toggle);
  }
  tools.append(zoom);
  return tools;
}
