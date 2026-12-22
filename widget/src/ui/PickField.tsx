import { t } from "../lib/i18n";
import type { Pick } from "../lib/api";

export const PICKS: Pick[] = ["all", "not_today", "no_answer_3", "no_answer_7", "no_answer_30"];
const PICK_KEY = "autodial.pick";

export function savedPick(): Pick {
  try {
    const raw = globalThis.localStorage?.getItem(PICK_KEY) ?? "all";
    return (PICKS as string[]).includes(raw) ? (raw as Pick) : "all";
  } catch {
    return "all";
  }
}

export function keepPick(pick: Pick): void {
  try {
    globalThis.localStorage?.setItem(PICK_KEY, pick);
  } catch {
    // private mode: the choice is just not remembered
  }
}

/** Who to call: everyone, not called today, or no answer in the last 3, 7 or 30 days. */
export function PickField({ value, onChange }: { value: Pick; onChange: (pick: Pick) => void }) {
  return (
    <div class="ld-field">
      <span class="ld-label">{t("start.pick")}</span>
      <select
        class="ld-input"
        data-field="pick"
        value={value}
        onChange={(e) => {
          const pick = (e.target as HTMLSelectElement).value as Pick;
          keepPick(pick);
          onChange(pick);
        }}
      >
        {PICKS.map((p) => (
          <option key={p} value={p}>
            {t(`start.pick.${p}`)}
          </option>
        ))}
      </select>
      {value !== "all" && <p class="ld-hint">{t("start.pick.hint")}</p>}
    </div>
  );
}
