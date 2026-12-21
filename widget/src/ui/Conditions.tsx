import type { Condition, LeadField, Meta } from "../lib/api";
import { t, type TextKey } from "../lib/i18n";

// A rule's extra conditions on the lead: a tag, the budget, or any lead field (UTM fields
// included). All of them must hold for the rule to take the lead.

const OPS: Record<string, string[]> = {
  tag: ["has", "not_has"],
  price: ["gte", "lte"],
  cf: ["equals", "not_equals", "contains", "filled", "empty"],
};

export function kindOf(field: string): "tag" | "price" | "cf" {
  return field === "tag" || field === "price" ? field : "cf";
}

export function conditionComplete(c: Condition): boolean {
  if (c.op === "filled" || c.op === "empty") return true;
  if (kindOf(c.field) === "price") return c.value.trim() !== "" && Number.isFinite(Number(c.value));
  return c.value.trim() !== "";
}

export function Conditions({ meta, value, onChange }: { meta: Meta; value: Condition[]; onChange: (next: Condition[]) => void }) {
  const fields: LeadField[] = meta.lead_fields ?? [];
  const update = (i: number, patch: Partial<Condition>) => onChange(value.map((c, j) => (j === i ? { ...c, ...patch } : c)));
  return (
    <div class="ld-conditions" data-section="conditions">
      {value.map((c, i) => {
        const kind = kindOf(c.field);
        const field = kind === "cf" ? fields.find((f) => `cf:${f.id}` === c.field) : undefined;
        const needsValue = c.op !== "filled" && c.op !== "empty";
        return (
          <div key={i} class="ld-row ld-condition" data-condition={i}>
            <select
              class="ld-input"
              data-field="field"
              value={c.field}
              onChange={(e) => {
                const next = (e.target as HTMLSelectElement).value;
                update(i, { field: next, op: OPS[kindOf(next)][0], value: "" });
              }}
            >
              <option value="tag">{t("cond.tag")}</option>
              <option value="price">{t("cond.price")}</option>
              {fields.map((f) => (
                <option key={f.id} value={`cf:${f.id}`}>
                  {f.name}
                </option>
              ))}
            </select>
            <select class="ld-input" data-field="op" value={c.op} onChange={(e) => update(i, { op: (e.target as HTMLSelectElement).value })}>
              {OPS[kind].map((op) => (
                <option key={op} value={op}>
                  {t(`cond.op.${op}` as TextKey)}
                </option>
              ))}
            </select>
            {needsValue &&
              (field && field.enums.length > 0 && c.op !== "contains" ? (
                <select class="ld-input" data-field="value" value={c.value} onChange={(e) => update(i, { value: (e.target as HTMLSelectElement).value })}>
                  <option value="">—</option>
                  {field.enums.map((en) => (
                    <option key={en.id} value={en.value}>
                      {en.value}
                    </option>
                  ))}
                </select>
              ) : (
                <input
                  class="ld-input"
                  data-field="value"
                  type={kind === "price" ? "number" : "text"}
                  value={c.value}
                  maxLength={500}
                  onInput={(e) => update(i, { value: (e.target as HTMLInputElement).value })}
                />
              ))}
            <button type="button" class="ld-link" data-action="remove-condition" onClick={() => onChange(value.filter((_, j) => j !== i))}>
              {t("common.delete")}
            </button>
          </div>
        );
      })}
      {value.length < 20 && (
        <button type="button" class="ld-btn ld-btn--small" data-action="add-condition" onClick={() => onChange([...value, { field: "tag", op: "has", value: "" }])}>
          + {t("cond.add")}
        </button>
      )}
    </div>
  );
}
