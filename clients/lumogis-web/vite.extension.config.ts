// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 Proptagon Pty Ltd
//
// Builds the browser extension in extension/ into dist-extension/. `--mode e2e` builds the variant
// the browser test loads: it grants the test hosts up front (Chrome's question can't be pressed by
// a program) and pauses for less; scripts/pack-extension.mjs refuses to pack it.

import { copyFileSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, type Plugin } from "vite";

const at = (path: string): string => fileURLToPath(new URL(path, import.meta.url));
const version = (JSON.parse(readFileSync(at("./package.json"), "utf8")) as { version: string }).version;

const E2E_HOSTS = [
  "https://market.test/*",
  "https://www.market.test/*",
  "https://www.facebook.com/*",
  "https://www.ebay.com.au/*",
  "http://127.0.0.1/*",
];

function manifestAndIcons(outDir: string, e2e: boolean): Plugin {
  return {
    name: "lumogis-extension-files",
    closeBundle() {
      const manifest = JSON.parse(readFileSync(at("./extension/manifest.json"), "utf8")) as Record<string, unknown>;
      manifest.version = version;
      if (e2e) manifest.host_permissions = E2E_HOSTS;
      writeFileSync(at(`./${outDir}/manifest.json`), JSON.stringify(manifest, null, 2));
      mkdirSync(at(`./${outDir}/icons`), { recursive: true });
      for (const icon of ["icon-192.png", "icon-512.png"]) copyFileSync(at(`./public/icons/${icon}`), at(`./${outDir}/icons/${icon}`));
    },
  };
}

export default defineConfig(({ mode }) => {
  const e2e = mode === "e2e";
  const outDir = e2e ? "dist-extension-e2e" : "dist-extension";
  return {
    root: at("./extension"),
    base: "./",
    publicDir: false as const,
    resolve: { alias: { "@": at("./src") } },
    plugins: [react(), tailwindcss(), manifestAndIcons(outDir, e2e)],
    build: {
      target: "chrome116",
      outDir: at(`./${outDir}`),
      emptyOutDir: true,
      sourcemap: false,
      modulePreload: false,
      rollupOptions: {
        input: { panel: at("./extension/panel.html"), background: at("./extension/background.ts") },
        output: { entryFileNames: (chunk) => (chunk.name === "background" ? "background.js" : "assets/[name]-[hash].js") },
      },
    },
  };
});
