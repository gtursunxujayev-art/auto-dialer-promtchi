import { rm } from "node:fs/promises";
import { resolve } from "node:path";
import { outDir } from "./options.mjs";

const out = outDir(resolve(import.meta.dirname, ".."));
for (const name of ["build", "dist", "widget.zip"]) {
  await rm(resolve(out, name), { recursive: true, force: true });
}
