import archiver from "archiver";
import { createWriteStream } from "node:fs";
import { cp, mkdir, readFile, writeFile } from "node:fs/promises";
import { resolve } from "node:path";
import { leftMenuEnabled, outDir } from "./options.mjs";

const root = resolve(import.meta.dirname, "..");
const out = outDir(root);
const dist = resolve(out, "dist");

/** manifest.json as packaged: without the left-menu icon (and its widget_page location) when DIAL_LEFT_MENU=0. */
async function manifest() {
  const data = JSON.parse(await readFile(resolve(root, "manifest.json"), "utf8"));
  if (!leftMenuEnabled()) {
    delete data.left_menu;
    data.locations = data.locations.filter((name) => name !== "widget_page");
  }
  return `${JSON.stringify(data, null, 2)}\n`;
}

await mkdir(dist, { recursive: true });
await Promise.all([
  cp(resolve(out, "build", "script.js"), resolve(dist, "script.js")),
  manifest().then((text) => writeFile(resolve(dist, "manifest.json"), text, "utf8")),
  cp(resolve(root, "style.css"), resolve(dist, "style.css")),
  cp(resolve(root, "i18n"), resolve(dist, "i18n"), { recursive: true }),
  cp(resolve(root, "images"), resolve(dist, "images"), { recursive: true }),
]);

const output = createWriteStream(resolve(out, "widget.zip"));
const archive = archiver("zip", { zlib: { level: 9 } });
const done = new Promise((resolveDone, reject) => {
  output.on("close", resolveDone);
  archive.on("error", reject);
});
archive.pipe(output);
archive.directory(dist, false);
await archive.finalize();
await done;
process.stdout.write(`wrote ${resolve(out, "widget.zip")}\n`);
