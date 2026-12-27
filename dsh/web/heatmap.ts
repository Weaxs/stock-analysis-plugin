import { el } from "./dom.js";
import { dir, fmtPct, num } from "./format.js";
import { api } from "./io.js";
import { fundamentalSymbol, hasCurrentQuote, hasExchangeIdentity, type WatchItem, type WatchRegion } from "./types.js";

interface Sector { name: string; kind: string; source: string }

export function showHeatmap(items: WatchItem[], regions: Record<WatchRegion, string>) {
  const dialog = el("dialog", "fin-dialog");
  dialog.setAttribute("aria-label", "自选热力图");
  const head = el("div", "fin-head");
  const progress = el("strong");
  const close = el("button", "", "关闭");
  close.onclick = () => dialog.close();
  head.append(progress, close);
  const body = el("div", "fin-body");
  const controller = new AbortController();
  dialog.onclose = () => { controller.abort(); dialog.remove(); };
  dialog.append(head, el("p", "fin-note", "打开时的自选快照 · 颜色越深涨跌越大，绝对涨跌幅达 3% 标记异动。缺少行业时取首个概念。"), body);
  document.body.append(dialog);
  dialog.showModal();

  const sectors = new Map<string, Sector | null>();
  function draw() {
    progress.textContent = "自选热力图 · " + sectors.size + "/" + items.length;
    const groups = new Map<string, HTMLElement>();
    for (const item of items) {
      const sector = sectors.get(item.symbol);
      const label = regions[item.region] + " · " + (sector ? sector.name + " · " + sector.kind :
        sector === undefined ? "正在查询" : "未分类");
      let grid = groups.get(label);
      if (!grid) {
        grid = el("div", "heat-grid");
        groups.set(label, grid);
      }
      const day = item.quote?.data_as_of || item.quote?.as_of || item.quote?.nav_date;
      const historical = !hasCurrentQuote(item);
      const pct = historical && !day ? null : num(item.quote?.change_pct);
      const tile = el("div", "heat-tile " + dir(pct));
      if (pct) tile.style.setProperty("--intensity", Math.min(40, 8 + Math.abs(pct) * 6) + "%");
      tile.title = [sector?.source, item.quote?.source, item.quote?.data_as_of || item.quote?.as_of].filter(Boolean).join(" · ");
      tile.append(el("span", "", item.quote?.name || item.symbol),
        el("strong", "", pct === null ? "暂无有效报价" : fmtPct(pct)),
        el("small", "", item.symbol + (!historical && pct !== null && Math.abs(pct) >= 3 ? " · 异动" : "")));
      if (day) tile.append(el("small", "", (historical ? "历史 · " : "") + day.slice(0, 10)));
      grid.append(tile);
    }
    body.replaceChildren(...Array.from(groups, ([name, grid]) => {
      const section = el("section");
      section.append(el("p", "fin-note", name + " · " + grid.children.length + " 只"), grid);
      return section;
    }));
  }
  draw();
  // Only look up classifications on demand. Leave capacity for price refreshes.
  const pending = items.slice();
  async function worker() {
    while (pending.length && !controller.signal.aborted) {
      const item = pending.shift()!;
      const { symbol } = item;
      const skip = !hasExchangeIdentity(item) || !fundamentalSymbol(symbol);
      const sector = skip ? null : await api<Sector>("./api/fundamentals?symbol=" + encodeURIComponent(symbol) + "&view=sector",
        { signal: controller.signal }).catch(() => null);
      if (controller.signal.aborted) return;
      sectors.set(symbol, sector);
      draw();
    }
  }
  void worker();
  void worker();
}
