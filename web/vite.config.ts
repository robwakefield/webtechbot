import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";

/** Emits a nested entrypoint so the static production host can serve /analyze directly. */
function analyzeEntrypoint(): Plugin {
  return {
    name: "analyze-entrypoint",
    enforce: "post",
    generateBundle(_options, bundle) {
      const index = bundle["index.html"];
      if (index?.type === "asset") {
        this.emitFile({ type: "asset", fileName: "analyze/index.html", source: index.source });
      }
    },
  };
}

export default defineConfig({
  plugins: [react(), analyzeEntrypoint()],
  server: {
    proxy: {
      "/agui": {
        target: "http://localhost:7777",
        changeOrigin: true,
      },
      "/workflows": {
        target: "http://localhost:7777",
        changeOrigin: true,
      },
    },
  },
});
