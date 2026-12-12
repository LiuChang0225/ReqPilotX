// All assets stay inside a single local file. The archive has no mutation or network transport.
import { writeFileSync, renameSync } from "node:fs";
import path from "node:path";
import react from "@vitejs/plugin-react";
import { build } from "vite";

const target = process.argv[2];
const entry = path.resolve("review-snapshot.tsx");
const source = `
  import { createRoot } from "react-dom/client";
  import "@reqpilotx/workbench-ui/styles/index.css";
  import "@reqpilotx/workbench-ui/styles/workbench.css";
  import { ProgramPage } from "./packages/workbench-ui/src/features/program/ProgramPage";
  import { loadProgramArchive } from "./packages/workbench-ui/src/features/program/program";

  const node = document.getElementById("snapshot");
  const snapshot = JSON.parse(node.textContent);
  node.remove();
  for (const [name, [type, binary]] of Object.entries(snapshot.assets)) {
    const bytes = Uint8Array.from(atob(binary), c => c.charCodeAt(0));
    snapshot.assets[name] = URL.createObjectURL(new Blob([bytes], { type }));
  }
  loadProgramArchive(snapshot);
  createRoot(document.getElementById("root")).render(<ProgramPage />);
`;
const result = await build({
  configFile: false,
  define: { "process.env.NODE_ENV": '"production"' },
  base: "./",
  plugins: [{
    name: "v3-snapshot",
    enforce: "pre",
    resolveId(id) { if (id === entry) return id; },
    load(id) { if (id === entry) return source; },
  }, react()],
  build: { write: false, lib: { entry, name: "Review", formats: ["iife"] }, minify: true, cssMinify: true },
});
const { output } = Array.isArray(result) ? result[0] : result;
const js = output.find((item) => item.type === "chunk").code.replaceAll("</script>", "<\\/script>");
const css = output.find((item) => item.fileName.endsWith(".css")).source;
const chunks = [];
for await (const chunk of process.stdin) chunks.push(chunk);
const data = Buffer.concat(chunks).toString("utf8").replaceAll("<", "\\u003c");
const html = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; base-uri 'none'; form-action 'none'; style-src 'unsafe-inline'; img-src data: blob:; script-src 'unsafe-inline'; connect-src 'none'">
<title>ReqPilotX · 原文核对</title><style>${css}</style></head>
<body><div id="root"></div><noscript>需要启用 JavaScript 才能审阅。</noscript>
<script type="application/json" id="snapshot">${data}</script><script>${js}</script></body></html>`;
const temporary = target + "." + process.pid + ".tmp";
writeFileSync(temporary, html, { mode: 0o600, flag: "wx" });
renameSync(temporary, target);
