/**
 * The boards of the relay's public pages (`/replay/{id}`, `/watch/{id}`): the dashboard's own board drawings and
 * view models, bundled as one small static script and stylesheet the relay serves.
 *
 *   npm run build:public   →  ../src/emporia/replay_files/boards.js, boards.css  (+ boards.SOURCE)
 *
 * Built from relayPage/boards.tsx and the same dashboard/src the other bundles use, not the whole dashboard: it
 * carries no router, no api client and no transport (nothing here fetches). One classic-script IIFE with its own
 * React that sets `window.EmporiaBoards = { mount }`. Not minified, so a reviewer reads what runs; no remote font.
 * `boards.SOURCE` is the digest of its inputs; tests/test_dashboard_plugin.py recomputes it.
 */
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import path from "path";
import { SHARED_INPUTS, pluginVersion, writeSourceDigest } from "./buildMeta.ts";
import { noRemoteFonts } from "./postcss.noRemoteFonts.ts";
import { cssModuleName } from "./src/cssModuleName.ts";

const KIT = path.resolve("src/ui/kit");
const OUT = "../src/emporia/replay_files";

/** What the committed bundle was built from. */
export const SOURCE_INPUTS = [...SHARED_INPUTS, "relayPage", "vite.public.config.ts"];

export default defineConfig({
  base: "./",
  plugins: [react(), writeSourceDigest(SOURCE_INPUTS, `${OUT}/boards.SOURCE`)],
  resolve: { alias: { "@kit": KIT } },
  define: {
    "process.env.NODE_ENV": JSON.stringify("production"),
    __EMPORIA_VERSION__: JSON.stringify(pluginVersion()),
  },
  css: {
    modules: { localsConvention: "camelCase", generateScopedName: cssModuleName },
    postcss: { plugins: [noRemoteFonts] },
  },
  publicDir: false,
  build: {
    outDir: OUT,
    minify: false,
    emptyOutDir: false,
    cssCodeSplit: false,
    lib: {
      entry: "relayPage/boards.tsx",
      name: "EmporiaBoards",
      formats: ["iife"],
      fileName: () => "boards.js",
    },
    rollupOptions: {
      output: {
        codeSplitting: false,
        assetFileNames: (a) => ((a.names?.[0] ?? a.name ?? "").endsWith(".css") ? "boards.css" : "assets/[name][extname]"),
      },
    },
  },
});
