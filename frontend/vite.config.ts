/// <reference types="vitest/config" />
import { fileURLToPath } from "node:url";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// Monaco's language features create their workers through a module that also
// imports every editor contribution; src/monacoWorkers.ts replaces it.
const monacoWorkers = {
  name: "duckpad-monaco-workers",
  enforce: "pre" as const,
  resolveId(source: string, importer: string | undefined) {
    if (
      source.endsWith("/internal/common/workers.js") &&
      importer?.includes("/monaco-editor/esm/vs/languages/features/")
    )
      return fileURLToPath(new URL("src/monacoWorkers.ts", import.meta.url));
  },
};

export default defineConfig({
  plugins: [monacoWorkers, react()],
  optimizeDeps: { rolldownOptions: { plugins: [monacoWorkers] } },
  build: { outDir: "../src/duckpad/static", emptyOutDir: true },
  server: { proxy: { "/api": "http://127.0.0.1:8765" } },
  test: {
    // Unit tests sit next to their sources; e2e/ holds the Playwright specs.
    // They run in Node; hook tests opt into a DOM with a
    // `// @vitest-environment happy-dom` comment.
    include: ["src/**/*.test.{ts,tsx}", "scripts/**/*.test.mjs"],
    restoreMocks: true,
    unstubGlobals: true,
  },
});
