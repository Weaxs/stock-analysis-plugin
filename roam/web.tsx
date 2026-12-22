import { BACKGROUND_CONTEXT, defineFacet, Translations, withAbortSignal } from "@earendil-works/pi-roam/v1";
import { appView, MonitoringIcon, useHeld } from "@earendil-works/pi-roam/v1/web";
import { Market, stock } from "./plugin.ts";
import { html, mount } from "./dashboard.js";

const messages = stock.messages({ en: { title: "Stock Analysis" }, "zh-Hans": { title: "股票分析" } });
const read = [] as const;

function Dashboard() {
  const hold = useHeld(Market, {}, read);
  if (hold.kind === "failed") return <p>{hold.error}</p>;
  if (hold.kind !== "ready") return <p>{hold.kind === "loading" ? "正在加载行情…" : "仅 Roam 所有者可访问股票分析"}</p>;
  return <iframe title="股票分析" srcDoc={html} style={{ width: "100%", height: "100%", border: 0 }}
    onLoad={event => {
      mount(event.currentTarget.contentWindow, async (path: string, init: RequestInit) => {
        const raw = await hold.held.plain.request({
          path, method: init.method ?? "GET", body: String(init.body ?? ""),
        }, init.signal ? withAbortSignal(init.signal, BACKGROUND_CONTEXT) : BACKGROUND_CONTEXT);
        const { status, value } = JSON.parse(raw);
        return Response.json(value, { status });
      });
    }} />;
}

export default defineFacet((_host, self) => {
  self.contribute(Translations, messages.translations);
  appView(self, { id: stock.app("dashboard"), title: messages.message("title"), icon: MonitoringIcon, component: Dashboard });
});
