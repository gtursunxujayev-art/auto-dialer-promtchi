import { describe, expect, it } from "vitest";
import { DICTS, setLang, t } from "../src/lib/i18n";

describe("i18n", () => {
  it("has the same keys in Uzbek and Russian", () => {
    expect(Object.keys(DICTS.ru).sort()).toEqual(Object.keys(DICTS.uz).sort());
  });

  it("writes Uzbek in the new Latin alphabet (no oʻ/gʻ apostrophes, no sh/ch digraphs)", () => {
    for (const text of Object.values(DICTS.uz)) {
      expect(text).not.toMatch(/[oOgG][ʻ'‘`]/);
      expect(text).not.toMatch(/\b\w*(sh|ch)\w*\b/i);
    }
  });

  it("has the same keys in English, which says Kommo and lead, never amoCRM or deal", () => {
    expect(Object.keys(DICTS.en).sort()).toEqual(Object.keys(DICTS.uz).sort());
    for (const text of Object.values(DICTS.en)) {
      expect(text).not.toMatch(/amocrm|\bdeals?\b/i);
    }
  });

  it("fills placeholders and switches language", () => {
    setLang("ru");
    expect(t("rules.next", { name: "Aziz" })).toBe("Следующий: Aziz");
    setLang("uz");
    expect(t("rules.next", { name: "Aziz" })).toBe("Navbatdagi: Aziz");
    setLang("en");
    expect(t("rules.next", { name: "Aziz" })).toBe("Next: Aziz");
  });
});
