// Browser entry loaded by the dsh Web shell; esbuild compiles it to dist/client.js as an IIFE.
// The host injects React through `require`, so only the few members used here are typed.

type Scheme = "light" | "dark";
type Element = unknown;
type Props = Record<string, unknown> | null;

interface ReactLike {
  createElement(type: unknown, props?: Props, ...children: Element[]): Element;
  useRef<T>(initial: T): { current: T };
  useState<T>(initial: () => T): [T, (value: T) => void];
  useEffect(effect: () => void | (() => void), deps?: unknown[]): void;
}

interface ThemeSnapshot {
  active: { colorScheme: Scheme };
}

interface ThemeContext {
  theme: { getTheme(): ThemeSnapshot };
  on(event: "theme/change", listener: (snapshot: ThemeSnapshot) => void): void;
}

interface ClientContext {
  get(name: "pluginNavigation"): { openBundle?(packageName: string): void } | undefined;
  inject(deps: ["theme"], callback: (ctx: ThemeContext) => void): void;
  effect?(callback: () => void | (() => void)): void;
  slots: {
    inject(name: string, callback: () => unknown): void;
    register(spec: Record<string, unknown>, component: unknown): unknown;
  };
}

declare global {
  interface Window {
    __ModuleLoader__: {
      load(module: { id: string; factory(require: (id: string) => unknown): unknown }): void;
    };
  }
}

window.__ModuleLoader__.load({
  id: "@weaxs/dsh-stock-analysis",
  factory(require) {
    const React = require("react") as ReactLike;
    const h = React.createElement;
    const PANEL = "stock-analysis";
    const SRC = "/stock-analysis/";

    function StockIcon(props?: { size?: number }) {
      const size = props?.size ?? 18;
      return h("svg", {
        width: size, height: size, viewBox: "0 0 24 24", fill: "none",
        stroke: "currentColor", strokeWidth: 1.6, strokeLinecap: "round", strokeLinejoin: "round",
        "aria-hidden": true,
      },
      h("path", { d: "M4 19V9M4 7V5M4 21v-2M10 16V4M10 2V1M10 19v-3M16 18V8M16 6V4M16 21v-3M22 15V5M22 3V2M22 19v-4" }),
      h("path", { d: "M2 9h4v10H2zM8 4h4v12H8zM14 8h4v10h-4zM20 5h4v10h-4z" }));
    }

    function apply(ctx: ClientContext) {
      const frames = new Set<HTMLIFrameElement>();
      let scheme: Scheme | null = null;
      // dsh design tokens forwarded to the iframe so the page follows the host theme.
      const tokenMap: Record<string, string> = {
        bg: "--dsw-alias-bg-base",
        surface: "--dsw-alias-bg-layer-1",
        surfaceSubtle: "--dsw-alias-bg-layer-2",
        text: "--dsw-alias-label-primary",
        muted: "--dsw-alias-label-secondary",
        border: "--dsw-alias-border-l2",
        accent: "--dsw-alias-button-primary-fill",
        onAccent: "--dsw-alias-label-primary-foreground",
      };
      const palette = () => {
        const style = getComputedStyle(document.body);
        return Object.fromEntries(
          Object.entries(tokenMap)
            .map(([key, token]) => [key, style.getPropertyValue(token).trim()])
            .filter(([, value]) => value),
        );
      };
      // Optional plugin-manager service; its page has the registry Update button for this bundle.
      const pluginPage = () => {
        try {
          const navigation = ctx.get("pluginNavigation");
          return typeof navigation?.openBundle === "function" ? navigation : null;
        } catch {
          return null;
        }
      };
      const post = (frame: HTMLIFrameElement) => {
        if (scheme && frame.contentWindow) {
          frame.contentWindow.postMessage({ type: "stock-analysis:theme", scheme, palette: palette(), pluginPage: Boolean(pluginPage()) }, location.origin);
        }
      };
      const onMessage = (event: MessageEvent<{ type?: string }>) => {
        if (event.origin !== location.origin || event.data?.type !== "stock-analysis:open-plugin") return;
        if (![...frames].some(frame => frame.contentWindow === event.source)) return;
        pluginPage()?.openBundle?.("@weaxs/dsh-stock-analysis");
      };
      if (typeof ctx.effect === "function") {
        ctx.effect(() => {
          window.addEventListener("message", onMessage);
          return () => window.removeEventListener("message", onMessage);
        });
      } else {
        window.addEventListener("message", onMessage);
      }
      ctx.inject(["theme"], c => {
        const push = (snapshot: ThemeSnapshot) => {
          scheme = snapshot.active.colorScheme;
          frames.forEach(post);
        };
        push(c.theme.getTheme());
        c.on("theme/change", push);
      });

      function DashboardPanel() {
        const ref = React.useRef<HTMLIFrameElement | null>(null);
        const drag = React.useRef<HTMLDivElement | null>(null);
        const [src] = React.useState(() => (scheme ? `${SRC}?theme=${scheme}` : SRC));
        const [bg] = React.useState(() => palette().bg || "transparent");
        React.useEffect(() => {
          const frame = ref.current;
          if (frame) frames.add(frame);
          return () => {
            if (frame) frames.delete(frame);
          };
        }, []);
        // Electron reads drag regions from the host document. Match the visible
        // header up to the first action, including after scrolling or resizing.
        React.useEffect(() => {
          const frame = ref.current;
          const region = drag.current;
          if (!frame || !region) return;
          let cleanup: (() => void) | undefined;
          const sync = () => {
            cleanup?.();
            const bar = frame.contentDocument?.querySelector(".bar");
            const actions = bar?.querySelector(".bar-actions");
            const view = frame.contentWindow;
            if (!bar || !actions || !view) return;
            const update = () => {
              region.style.width = actions.getBoundingClientRect().left + "px";
              region.style.height = Math.max(0, bar.getBoundingClientRect().bottom) + "px";
            };
            const observer = new ResizeObserver(update);
            observer.observe(bar);
            observer.observe(actions);
            view.addEventListener("resize", update);
            view.addEventListener("scroll", update);
            update();
            cleanup = () => {
              observer.disconnect();
              view.removeEventListener("resize", update);
              view.removeEventListener("scroll", update);
            };
          };
          frame.addEventListener("load", sync);
          sync();
          return () => {
            frame.removeEventListener("load", sync);
            cleanup?.();
          };
        }, []);
        const dashboard = h("iframe", {
          ref, src, title: "股票仪表盘", allow: "fullscreen", referrerPolicy: "no-referrer",
          onLoad: (event: { currentTarget: HTMLIFrameElement }) => post(event.currentTarget),
          style: { width: "100%", height: "100%", border: 0, display: "block", background: bg },
        });
        if (document.documentElement.dataset.platform !== "darwin") return dashboard;
        return h("div", { style: { position: "relative", height: "100%", width: "100%" } },
          dashboard,
          h("div", {
            ref: drag, "data-window-drag": "", "aria-hidden": true,
            style: { position: "absolute", top: 0, left: 0 },
          }));
      }

      ctx.slots.inject("sidebar.panellist", () =>
        ctx.slots.register({ name: "sidebar.panellist", id: PANEL, order: 7, label: "股票仪表盘" }, StockIcon));
      ctx.slots.inject("main", () => ctx.slots.register({ name: "main", key: PANEL }, DashboardPanel));
    }

    return { isPlugin: true, inject: ["slots"], apply };
  },
});

export {};
