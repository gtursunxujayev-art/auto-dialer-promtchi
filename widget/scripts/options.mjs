// Settings shared by the build scripts.

/** esbuild options for the Preact TSX sources. */
export const jsxOptions = { jsx: "automatic", jsxImportSource: "preact" };

/** UTF-8 text, not `\uXXXX` escapes (Uzbek and Russian letters stay readable and small). */
export const outputOptions = { charset: "utf8" };

/** The left-menu shortcut ("left_menu" in manifest.json) is on unless LEAD_LEFT_MENU=0. */
export function leftMenuEnabled() {
  return process.env.LEAD_LEFT_MENU !== "0";
}

/** Where build/, dist/ and widget.zip go: the widget folder unless LEAD_OUT_DIR names another
 * (the build tests use a temporary one, so `npm test` never replaces the release artifacts). */
export function outDir(root) {
  return process.env.LEAD_OUT_DIR || root;
}
