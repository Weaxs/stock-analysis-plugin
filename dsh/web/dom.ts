const SVG_NS = "http://www.w3.org/2000/svg";

export function $<T extends HTMLElement = HTMLElement>(id: string): T {
  const node = document.getElementById(id);
  if (!node) throw new Error(`missing #${id}`);
  return node as T;
}

export function el<K extends keyof HTMLElementTagNameMap>(tag: K, className?: string, text?: unknown): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

export function svgEl<K extends keyof SVGElementTagNameMap>(tag: K, attrs: Record<string, string | number> = {}): SVGElementTagNameMap[K] {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, String(value));
  return node;
}

export function icon(paths: string[], size = 14): SVGSVGElement {
  const node = svgEl("svg", { viewBox: "0 0 20 20", width: size, height: size, fill: "none", stroke: "currentColor", "stroke-width": 1.8, "stroke-linecap": "round", "aria-hidden": "true" });
  for (const d of paths) node.append(svgEl("path", { d }));
  return node;
}

export function skeleton(width: number): HTMLSpanElement {
  const node = el("span", "sk");
  node.style.width = `${width}px`;
  return node;
}

export interface SubpageOptions {
  title: string;
  subtitle?: HTMLElement;
  ariaLabel: string;
  className?: string;
  onClose: () => void;
}

export interface SubpageHandle {
  root: HTMLElement;
  head: HTMLElement;
  card: HTMLElement;
  close: () => void;
}

let activeSubpageClose: ((replacing?: boolean) => void) | null = null;
const subpageSession = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
let subpageSeq = 0;

function canUseTopHistory(): boolean {
  try {
    return typeof window !== "undefined"
      && window.self === window.top
      && typeof window.history !== "undefined"
      && typeof window.history.pushState === "function"
      && window.location?.protocol !== "about:";
  } catch {
    return false;
  }
}

export function openSubpage(opts: SubpageOptions): SubpageHandle {
  const replacing = activeSubpageClose !== null;
  activeSubpageClose?.(true);

  const app = document.querySelector?.<HTMLElement>(".app") ?? null;
  const tip = document.getElementById?.("tip") ?? null;
  const prevScrollY = typeof window !== "undefined" ? (window.scrollY || 0) : 0;
  // Avoid `instanceof HTMLElement` so focus restoration works across iframe realms (e.g. Pi Roam).
  const active = typeof document !== "undefined" ? (document.activeElement as HTMLElement | null) : null;
  const prevFocus = active && typeof active.focus === "function" ? active : null;

  if (tip) tip.hidden = true;
  if (app) app.hidden = true;

  const root = el("section", opts.className ? `fin-page ${opts.className}` : "fin-page");
  root.setAttribute("role", "region");
  root.setAttribute("aria-label", opts.ariaLabel);

  const head = el("header", "fin-page-head");
  const back = el("button", "btn ghost fin-back");
  back.type = "button";
  back.append(icon(["M12.5 4.5 7 10l5.5 5.5"], 15), el("span", "", "返回"));
  const titleWrap = el("div", "fin-page-title");
  titleWrap.append(el("h1", "", opts.title));
  if (opts.subtitle) titleWrap.append(opts.subtitle);
  head.append(back, titleWrap);

  const card = el("div", "fin-page-card");
  root.append(head, card);

  const token = `${subpageSession}:${++subpageSeq}`;
  let pushed = false;
  if (canUseTopHistory()) {
    try {
      if (replacing && (window.history.state as { stockSubpage?: string | number } | null)?.stockSubpage != null) {
        window.history.replaceState({ stockSubpage: token }, "");
      } else {
        window.history.pushState({ stockSubpage: token }, "");
      }
      pushed = true;
    } catch {
      pushed = false;
    }
  }

  let closed = false;
  const onKeydown = (e: KeyboardEvent) => {
    if (e.key === "Escape" && !e.defaultPrevented && !e.isComposing) {
      e.preventDefault();
      close(false, false);
    }
  };
  const onPopstate = () => {
    if ((window.history.state as { stockSubpage?: string | number } | null)?.stockSubpage !== token) {
      close(true, false);
    }
  };

  const close = (fromPopstate = false, isReplacing = false) => {
    if (closed) return;
    closed = true;
    if (activeSubpageClose === closeOuter) activeSubpageClose = null;
    document.removeEventListener?.("keydown", onKeydown);
    if (typeof window !== "undefined") window.removeEventListener?.("popstate", onPopstate);
    opts.onClose();
    root.remove();
    if (!isReplacing) {
      if (app) app.hidden = false;
      if (typeof window !== "undefined") window.scrollTo?.(0, prevScrollY);
      if (prevFocus && prevFocus.isConnected) prevFocus.focus?.();
      if (pushed && !fromPopstate && canUseTopHistory()) {
        try {
          if ((window.history.state as { stockSubpage?: string | number } | null)?.stockSubpage === token) {
            window.history.back();
          }
        } catch { /* ignore history restrictions */ }
      }
    }
  };
  const closeOuter = (isReplacing = false) => close(false, isReplacing);
  activeSubpageClose = closeOuter;

  back.onclick = () => close(false, false);
  document.addEventListener?.("keydown", onKeydown);
  if (pushed && typeof window !== "undefined") {
    window.addEventListener?.("popstate", onPopstate);
  }

  document.body.append(root);
  if (typeof window !== "undefined") window.scrollTo?.(0, 0);
  back.focus?.();

  return { root, head, card, close: () => close(false, false) };
}
