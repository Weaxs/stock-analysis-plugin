import { BACKGROUND_CONTEXT, defineFacet, Translations, withAbortSignal } from "@earendil-works/pi-roam/v1";
import { appView, MonitoringIcon, plugin, useHeld, useLinks } from "@earendil-works/pi-roam/v1/web";
import * as transcript from "@earendil-works/pi-roam/v1/web/transcript";
import { useEffect } from "react";
import { Market, stock } from "./plugin.ts";
import { html, mount } from "./dashboard.js";

const messages = stock.messages({ en: { title: "Stock Analysis" }, "zh-Hans": { title: "股票分析" } });
const read = [] as const;
const app = stock.app("dashboard");
const sidebar = html.replace("<html ", '<html data-sidebar="true" ');
const composers = new Set<transcript.ComposerButtonProps>();

function DraftTarget(props: transcript.ComposerButtonProps) {
  useEffect(() => {
    if (!props.where.session || !props.where.conversation) return;
    composers.add(props);
    return () => { composers.delete(props); };
  }, [props]);
  return null;
}

function Dashboard({ pane }: { pane?: transcript.SidePartProps<undefined> }) {
  const links = useLinks();
  const hold = useHeld(Market, {}, read);
  if (hold.kind === "failed") return <p>{hold.error}</p>;
  if (hold.kind !== "ready") return <p>{hold.kind === "loading" ? "正在加载行情…" : "仅 Roam 所有者可访问股票分析"}</p>;
  return <iframe title="股票分析" srcDoc={pane ? sidebar : html} style={{ width: "100%", height: "100%", border: 0 }}
    onLoad={event => {
      const frame = event.currentTarget.contentWindow;
      if (!frame) return;
      mount(frame, async (path: string, init: RequestInit) => {
        const raw = await hold.held.plain.request({
          path, method: init.method ?? "GET", body: String(init.body ?? ""),
        }, init.signal ? withAbortSignal(init.signal, BACKGROUND_CONTEXT) : BACKGROUND_CONTEXT);
        const { status, value } = JSON.parse(raw);
        return Response.json(value, { status });
      }, ({ type, prompt }: { type: string; prompt?: string }) => {
        if (!pane) return;
        if (type === "stock-analysis:open-dashboard") {
          links.open({ kind: "workspace", workspace: pane.session }, { kind: "app", app });
        }
        if (type !== "stock-analysis:ask-agent" || !prompt) return;
        const targets = [...composers].filter(({ where }) =>
          where.session === pane.session && where.conversation === pane.conversation);
        if (targets.length === 1 && typeof targets[0].insert === "function") {
          targets[0].insert(prompt);
          targets[0].focus();
        } else {
          frame.postMessage({ type: "stock-analysis:copy", prompt }, location.origin);
        }
      });
      if (pane) frame.postMessage({ type: "stock-analysis:theme", draft: !!transcript.composerPart }, location.origin);
    }} />;
}

export default defineFacet((_host, self) => {
  self.contribute(Translations, messages.translations);
  const title = messages.message("title");
  appView(self, { id: app, title, icon: MonitoringIcon, component: () => <Dashboard /> });
  const web = plugin("weaxs.stock");
  if (!web.sidePart || !transcript.SessionParts || !transcript.sidePart) return;
  self.contribute(transcript.SessionParts, [transcript.sidePart({
    token: web.sidePart<undefined>("watchlist"), title, icon: MonitoringIcon,
    component: pane => <Dashboard key={JSON.stringify([pane.session, pane.conversation])} pane={pane} />,
  })]);
  transcript.composerPart?.(self, { slot: "footer", part: stock.id("research"), component: DraftTarget });
});
