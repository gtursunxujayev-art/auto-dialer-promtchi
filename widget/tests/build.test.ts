import { spawnSync } from "node:child_process";
import { mkdtempSync, readdirSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { afterAll, describe, expect, it } from "vitest";

const OUT = mkdtempSync(join(tmpdir(), "autodial-build-"));
afterAll(() => rmSync(OUT, { recursive: true, force: true }));

function run(script: string, extra: Record<string, string> = {}) {
  const env: NodeJS.ProcessEnv = { ...process.env, LEAD_OUT_DIR: OUT, NODE_ENV: "development" };
  delete env.LEAD_API_BASE;
  Object.assign(env, extra);
  return spawnSync("node", [script], { env, encoding: "utf8" });
}

describe("build", () => {
  it("makes an AMD script with the API base and the styles inside", () => {
    expect(run("scripts/build.mjs", { LEAD_API_BASE: "https://lead.example.com/" }).status).toBe(0);
    const script = readFileSync(join(OUT, "build/script.js"), "utf8");
    expect(script.startsWith('define(["jquery"]')).toBe(true);
    expect(script).toContain("https://lead.example.com");
    expect(script).not.toContain("__API_BASE_URL__");
    expect(script).toContain(".ld-root");
    expect(script).toContain("Lid taqsimlaş");
    expect(script).not.toMatch(/\\u04[0-9a-fA-F]{2}/);
    // amoCRM's archive check rejects the browser's own dialogs ("Unexpected confirm").
    expect(script).not.toMatch(/\b(confirm|alert|prompt)\s*\(/);
    // amoCRM support: read the APP global, not the old AMOCRM one.
    expect(script).not.toContain("AMOCRM");
    expect(script).toContain("APP");
    // amoCRM code audit (2026-12-15): no console logging; it rejected console.log.
    expect(script).not.toMatch(/\bconsole\./);
  });

  it("has no console calls in the source that moderators read", () => {
    // The source zip sent to the code audit holds src/ and scripts/: it was rejected for a
    // console.log there (a build script), so neither folder may call console at all.
    const files = (dir: string): string[] =>
      readdirSync(dir, { withFileTypes: true }).flatMap((e) =>
        e.isDirectory() ? files(join(dir, e.name)) : [join(dir, e.name)],
      );
    const offenders = ["src", "scripts"]
      .flatMap(files)
      .filter((f) => /\bconsole\./.test(readFileSync(f, "utf8")));
    expect(offenders).toEqual([]);
  });

  it("refuses a production build without LEAD_API_BASE", () => {
    expect(run("scripts/build.mjs", { NODE_ENV: "production" }).status).not.toBe(0);
  });

  it("packages the manifest, with or without the left menu", () => {
    expect(run("scripts/build.mjs", { LEAD_API_BASE: "https://x.test" }).status).toBe(0);
    expect(run("scripts/package.mjs").status).toBe(0);
    const manifest = JSON.parse(readFileSync(join(OUT, "dist/manifest.json"), "utf8"));
    expect(manifest.left_menu.autodial).toBeTruthy();
    expect(run("scripts/package.mjs", { LEAD_LEFT_MENU: "0" }).status).toBe(0);
    const bare = JSON.parse(readFileSync(join(OUT, "dist/manifest.json"), "utf8"));
    expect(bare.left_menu).toBeUndefined();
    expect(bare.locations).not.toContain("widget_page");
  });
});
