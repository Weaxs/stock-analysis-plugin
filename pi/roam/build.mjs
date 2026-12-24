import { build } from "esbuild";
import { writeFile, copyFile, mkdir, readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../../", import.meta.url));
process.chdir(root);
const out = process.argv[2] ?? "pi/roam/dist";
await mkdir(out, { recursive: true });
const { version } = JSON.parse(await readFile("package.json", "utf8"));
const manifest = JSON.parse(await readFile("pi/roam/plugin.json", "utf8"));
await writeFile(out + "/plugin.json", JSON.stringify({ ...manifest, version }));
for (const file of ["plugin.ts", "web.tsx", "README.md"]) {
  await copyFile("pi/roam/" + file, out + "/" + file);
}
// Scope the shared page to its own document and timers. Roam supplies fetch over its authenticated RPC.
// The script runs in the host realm, so postMessage would identify the parent, not the sending iframe.
const app = await build({
  entryPoints: ["dsh/web/app.ts"], bundle: true, write: false, target: "es2020",
  define: { "window.parent.postMessage": "notifyHost" },
});
await build({
  entryPoints: ["pi/roam/server.ts"], bundle: true, platform: "node", format: "esm",
  external: ["@earendil-works/*", "./plugin.ts"], outfile: out + "/server.ts",
});

const css = await readFile("dsh/web/style.css", "utf8");
const html = (await readFile("dsh/web/index.html", "utf8"))
  .replace('<link rel="stylesheet" href="./style.css">', "")
  .replace('<script src="./app.js" defer></script>', "")
  .replace("DeepSeek Harness", "Pi Roam");
await writeFile(out + "/dashboard.js", `
export const html = ${JSON.stringify(html)};
export function mount(window, fetch, notifyHost) {
  const { document, location, navigator } = window;
  // A Roam origin can serve different owners. Keep this mount's state in the page only.
  // Drop legacy copies of the two dashboard keys, without touching the host's other data.
  const localStorage = {
    getItem(key) { window.localStorage.removeItem(key); return null; },
    setItem() {},
  };
  const sheet = new window.CSSStyleSheet();
  sheet.replaceSync(${JSON.stringify(css)});
  document.adoptedStyleSheets = [sheet];
  const setTimeout = window.setTimeout.bind(window);
  const clearTimeout = window.clearTimeout.bind(window);
  ${app.outputFiles[0].text}
}
`);
await writeFile(out + "/tsconfig.json", JSON.stringify({
  extends: "@earendil-works/pi-roam/tsconfig.plugin.json", include: ["*.ts", "*.tsx"],
}));
await writeFile(out + "/package.json", JSON.stringify({
  name: "weaxs-stock-roam", version, private: true, type: "module",
  devDependencies: { "@earendil-works/pi-roam": "1.11.0" },
  peerDependencies: { "@earendil-works/pi-roam": "^1.10.0" },
}));
