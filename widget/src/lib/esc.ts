const ENTITIES: Record<string, string> = {
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
  "{": "&#123;",
  "}": "&#125;",
};

/** HTML-escape any value for use in text or in a quoted attribute. null and undefined are empty.
 * Braces are encoded too: amoCRM runs rendered strings through Twig, so `{{ }}` would be
 * evaluated. Views must always write `esc(t(...))` and `esc(value)`. */
export function esc(value: unknown): string {
  if (value === null || value === undefined) return "";
  return String(value).replace(/[&<>"'{}]/g, (ch) => ENTITIES[ch]);
}
