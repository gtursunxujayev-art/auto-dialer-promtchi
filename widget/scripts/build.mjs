import { build, transform } from "esbuild";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { resolve } from "node:path";
import { jsxOptions, outputOptions, leftMenuEnabled, outDir } from "./options.mjs";

const root = resolve(import.meta.dirname, "..");
const out = resolve(outDir(root), "build");
const PLACEHOLDER_BASE = "http://localhost:8000";

function apiBase() {
  const given = process.env.LEAD_API_BASE;
  if (!given) {
    if (process.env.NODE_ENV === "production") {
      process.stderr.write("LEAD_API_BASE is required when NODE_ENV=production\n");
      process.exit(1);
    }
    process.stderr.write(`warning: LEAD_API_BASE is not set, using ${PLACEHOLDER_BASE} (not for production)\n`);
    return PLACEHOLDER_BASE;
  }
  const base = given.replace(/\/+$/, "");
  if (!/^https?:\/\/[^\s"'\\]+$/.test(base)) {
    process.stderr.write("LEAD_API_BASE must be an http(s) URL without spaces or quotes\n");
    process.exit(1);
  }
  return base;
}

const base = apiBase();
const leftMenu = leftMenuEnabled();
// amoCRM does not reliably attach the archive's style.css, so the styles travel inside script.js.
const css = (await transform(await readFile(resolve(root, "style.css"), "utf8"), { loader: "css", minify: true })).code.trim();
const bundle = await build({
  entryPoints: [resolve(root, "src", "index.tsx")],
  bundle: true,
  write: false,
  format: "iife",
  globalName: "__autodial",
  target: "es2019",
  ...jsxOptions,
  ...outputOptions,
  minify: true,
  // Lets the initMenuPage callback stay inert when package.mjs drops "left_menu".
  define: { __LEAD_LEFT_MENU__: JSON.stringify(leftMenu), __LEAD_CSS__: JSON.stringify(css) },
  legalComments: "none",
  logLevel: "warning",
});

// A function, not a string: `$&` or `$$` in the base must not act as replacement patterns.
const code = bundle.outputFiles[0].text.replaceAll("__API_BASE_URL__", () => base);
const script = `define(["jquery"], function ($) {\n${code}\nreturn __autodial.createWidget($);\n});\n`;
await mkdir(out, { recursive: true });
await writeFile(resolve(out, "script.js"), script.replace(/\r\n/g, "\n"), "utf8");
process.stdout.write(`built ${resolve(out, "script.js")} (API base ${base}, left menu ${leftMenu ? "on" : "off"})\n`);
