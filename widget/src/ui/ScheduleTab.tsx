import { useEffect, useState } from "preact/hooks";
import type { Api, Hours, Meta, RepSchedule, Schedules } from "../lib/api";
import { t, type TextKey } from "../lib/i18n";

// The Schedule tab: the account's time zone and each rep's working hours (a weekly plan or a
// shift pattern such as 2 on / 2 off, plus single dates: days off or other hours, for up to a
// year ahead). A rule with "only reps on shift" uses them; a rep without a schedule works any time.

export const ZONES = [
  "Asia/Tashkent",
  "Asia/Samarkand",
  "Asia/Almaty",
  "Asia/Bishkek",
  "Asia/Dushanbe",
  "Asia/Ashgabat",
  "Asia/Baku",
  "Asia/Tbilisi",
  "Asia/Yerevan",
  "Asia/Dubai",
  "Europe/Moscow",
  "Europe/Kaliningrad",
  "Europe/Samara",
  "Asia/Yekaterinburg",
  "Asia/Omsk",
  "Asia/Novosibirsk",
  "Europe/Minsk",
  "Europe/Kyiv",
  "Europe/Istanbul",
  "Europe/London",
  "Europe/Berlin",
  "UTC",
];
const DAYS = [1, 2, 3, 4, 5, 6, 7];
const DEFAULT_HOURS: Hours = ["09:00", "18:00"];

export function weekPlan(): RepSchedule {
  return { kind: "week", week: Object.fromEntries(DAYS.map((d) => [String(d), d <= 5 ? [DEFAULT_HOURS] : []])), days: {} };
}

export function shiftPlan(today: string): RepSchedule {
  return { kind: "shift", shift: { start: today, on: 2, off: 2, hours: [["09:00", "21:00"]] }, days: {} };
}

function isoToday(): string {
  const d = new Date();
  const p = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

function HoursInput({ value, disabled, onChange }: { value: Hours; disabled: boolean; onChange: (h: Hours) => void }) {
  return (
    <span class="ld-hours">
      <input class="ld-input ld-input--time" type="time" value={value[0]} disabled={disabled} onInput={(e) => onChange([(e.target as HTMLInputElement).value, value[1]])} />
      –
      <input class="ld-input ld-input--time" type="time" value={value[1]} disabled={disabled} onInput={(e) => onChange([value[0], (e.target as HTMLInputElement).value])} />
    </span>
  );
}

export function RepPlan({
  plan,
  readOnly,
  onChange,
}: {
  plan: RepSchedule | undefined;
  readOnly: boolean;
  onChange: (plan: RepSchedule | undefined) => void;
}) {
  const kind = plan?.kind ?? "any";
  const days = plan?.days ?? {};
  const [newDay, setNewDay] = useState("");
  const setDays = (next: Record<string, Hours[]>) => plan && onChange({ ...plan, days: next });
  return (
    <div class="ld-plan">
      <select
        class="ld-input"
        data-field="kind"
        value={kind}
        disabled={readOnly}
        onChange={(e) => {
          const v = (e.target as HTMLSelectElement).value;
          onChange(v === "week" ? weekPlan() : v === "shift" ? shiftPlan(isoToday()) : undefined);
        }}
      >
        {(["any", "week", "shift"] as const).map((k) => (
          <option key={k} value={k}>
            {t(`sched.kind.${k}` as TextKey)}
          </option>
        ))}
      </select>
      {plan?.kind === "week" && (
        <div class="ld-week">
          {DAYS.map((d) => {
            const hours = plan.week?.[String(d)] ?? [];
            const on = hours.length > 0;
            return (
              <div key={d} class="ld-row ld-week__day" data-day={d}>
                <label class="ld-check">
                  <input
                    type="checkbox"
                    checked={on}
                    disabled={readOnly}
                    onChange={(e) =>
                      onChange({ ...plan, week: { ...plan.week, [String(d)]: (e.target as HTMLInputElement).checked ? [DEFAULT_HOURS] : [] } })
                    }
                  />
                  {t(`day.${d}` as TextKey)}
                </label>
                {on && (
                  <HoursInput
                    value={hours[0]}
                    disabled={readOnly}
                    onChange={(h) => onChange({ ...plan, week: { ...plan.week, [String(d)]: [h] } })}
                  />
                )}
              </div>
            );
          })}
        </div>
      )}
      {plan?.kind === "shift" && plan.shift && (
        <div class="ld-row ld-shift">
          <label class="ld-field">
            <span class="ld-label">{t("sched.shift_start")}</span>
            <input class="ld-input" type="date" value={plan.shift.start} disabled={readOnly} onInput={(e) => onChange({ ...plan, shift: { ...plan.shift!, start: (e.target as HTMLInputElement).value } })} />
          </label>
          <label class="ld-field">
            <span class="ld-label">{t("sched.shift_on")}</span>
            <input class="ld-input ld-input--num" type="number" min={1} max={31} value={plan.shift.on} disabled={readOnly} onInput={(e) => onChange({ ...plan, shift: { ...plan.shift!, on: Math.max(1, Number((e.target as HTMLInputElement).value) || 1) } })} />
          </label>
          <label class="ld-field">
            <span class="ld-label">{t("sched.shift_off")}</span>
            <input class="ld-input ld-input--num" type="number" min={0} max={31} value={plan.shift.off} disabled={readOnly} onInput={(e) => onChange({ ...plan, shift: { ...plan.shift!, off: Math.max(0, Number((e.target as HTMLInputElement).value) || 0) } })} />
          </label>
          <label class="ld-field">
            <span class="ld-label">{t("sched.shift_hours")}</span>
            <HoursInput value={plan.shift.hours[0] ?? DEFAULT_HOURS} disabled={readOnly} onChange={(h) => onChange({ ...plan, shift: { ...plan.shift!, hours: [h] } })} />
          </label>
        </div>
      )}
      {plan && (
        <div class="ld-days">
          <span class="ld-label">{t("sched.days")}</span>
          {Object.keys(days)
            .sort()
            .map((day) => {
              const off = days[day].length === 0;
              return (
                <div key={day} class="ld-row" data-date={day}>
                  <span>{day}</span>
                  <label class="ld-check">
                    <input
                      type="checkbox"
                      checked={off}
                      disabled={readOnly}
                      onChange={(e) => setDays({ ...days, [day]: (e.target as HTMLInputElement).checked ? [] : [DEFAULT_HOURS] })}
                    />
                    {t("sched.day_off")}
                  </label>
                  {!off && <HoursInput value={days[day][0]} disabled={readOnly} onChange={(h) => setDays({ ...days, [day]: [h] })} />}
                  {!readOnly && (
                    <button
                      type="button"
                      class="ld-link"
                      onClick={() => {
                        const next = { ...days };
                        delete next[day];
                        setDays(next);
                      }}
                    >
                      {t("common.delete")}
                    </button>
                  )}
                </div>
              );
            })}
          {!readOnly && (
            <div class="ld-row">
              <input class="ld-input" type="date" data-field="new-day" value={newDay} onInput={(e) => setNewDay((e.target as HTMLInputElement).value)} />
              <button
                type="button"
                class="ld-btn ld-btn--small"
                data-action="add-day"
                disabled={!newDay}
                onClick={() => {
                  setDays({ ...days, [newDay]: [] });
                  setNewDay("");
                }}
              >
                + {t("sched.add_day")}
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

export function ScheduleTab({ api, meta }: { api: Api; meta: Meta }) {
  const [data, setData] = useState<Schedules | null>(null);
  const [failed, setFailed] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState(false);
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    api.schedules().then(setData, () => setFailed(true));
  }, []);
  if (failed) return <p class="ld-error">{t("common.error")}</p>;
  if (!data) return <p class="ld-muted">{t("common.loading")}</p>;
  const readOnly = !meta.is_admin;
  const zones = ZONES.includes(data.timezone) ? ZONES : [data.timezone, ...ZONES];
  const change = (next: Schedules) => {
    setSaved(false);
    setData(next);
  };
  async function save() {
    if (!data) return;
    setSaving(true);
    setError(false);
    try {
      setData(await api.saveSchedules(data));
      setSaved(true);
    } catch {
      setError(true);
    } finally {
      setSaving(false);
    }
  }
  return (
    <div class="ld-stack" data-tab-body="schedule">
      <p class="ld-hint">{t("sched.intro")}</p>
      {readOnly && <p class="ld-muted">{t("common.admin_only")}</p>}
      <label class="ld-field">
        <span class="ld-label">{t("sched.timezone")}</span>
        <select class="ld-input" name="timezone" value={data.timezone} disabled={readOnly} onChange={(e) => change({ ...data, timezone: (e.target as HTMLSelectElement).value })}>
          {zones.map((z) => (
            <option key={z} value={z}>
              {z}
            </option>
          ))}
        </select>
      </label>
      {meta.users
        .filter((u) => u.active)
        .map((u) => (
          <div key={u.id} class="ld-card" data-user={u.id}>
            <b>{u.name}</b>
            <RepPlan
              plan={data.schedules[String(u.id)]}
              readOnly={readOnly}
              onChange={(plan) => {
                const schedules = { ...data.schedules };
                if (plan) schedules[String(u.id)] = plan;
                else delete schedules[String(u.id)];
                change({ ...data, schedules });
              }}
            />
          </div>
        ))}
      {error && <p class="ld-error" role="alert">{t("common.error")}</p>}
      {saved && <p class="ld-hint" role="status">{t("sched.saved")}</p>}
      {!readOnly && (
        <div class="ld-actions">
          <button type="button" class="ld-btn ld-btn--primary" data-action="save-schedules" disabled={saving} onClick={save}>
            {t("common.save")}
          </button>
        </div>
      )}
    </div>
  );
}
