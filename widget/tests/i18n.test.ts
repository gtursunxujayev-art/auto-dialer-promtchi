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

  it("never calls the paid widget free", () => {
    for (const dict of Object.values(DICTS)) {
      for (const text of Object.values(dict)) {
        expect(text).not.toMatch(/\bfree\b|бесплатн|\bbepul/i);
      }
    }
  });

  it("fills placeholders and switches language", () => {
    setLang("ru");
    expect(t("dial.attempt", { n: 2, max: 3 })).toBe("Попытка 2 из 3");
    setLang("uz");
    expect(t("dial.attempt", { n: 2, max: 3 })).toBe("2-uriniş, jami 3");
    setLang("en");
    expect(t("dial.attempt", { n: 2, max: 3 })).toBe("Try 2 of 3");
  });
});

describe("store texts", () => {
  it("follow the amoCRM and Kommo review rules", async () => {
    const { readFileSync } = await import("node:fs");
    const en = JSON.parse(readFileSync("i18n/en.json", "utf8"));
    const ru = JSON.parse(readFileSync("i18n/ru.json", "utf8"));
    expect(en.widget.name).toMatch(/ by Promtchi$/);
    expect(en.widget.description.length).toBeLessThanOrEqual(400);
    const enText = JSON.stringify(en);
    expect(enText).not.toMatch(/amocrm|\bdeals?\b|\bfree\b/i);
    expect(JSON.stringify(ru)).not.toMatch(/kommo|бесплатн/i);
  });
});
