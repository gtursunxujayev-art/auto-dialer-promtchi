import { defineConfig } from "vitest/config";

export default defineConfig({
  oxc: { jsx: { runtime: "automatic", importSource: "preact" } },
  define: { __LEAD_LEFT_MENU__: "true", __LEAD_CSS__: JSON.stringify(".ld-root{color:#123}") },
  test: {
    environment: "happy-dom",
  },
});
