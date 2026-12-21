import { useEffect, useState } from "preact/hooks";
import type { Api, DialSettings, Meta } from "../lib/api";
import { t, type TextKey } from "../lib/i18n";

/** "pipelineId:statusId" of a stage picker, "" for none. */
function stageValue(p: number | null, s: number | null): string {
  return p && s ? `${p}:${s}` : "";
}

function StagePick({ meta, value, onChange }: { meta: Meta; value: string; onChange: (p: number | null, s: number | null) => void }) {
  return (
    <select
      class="ld-input"
      value={value}
      onChange={(e) => {
        const raw = (e.target as HTMLSelectElement).value;
        if (!raw) return onChange(null, null);
        const [p, s] = raw.split(":").map(Number);
        onChange(p, s);
      }}
    >
      <option value="">{t("settings.keep")}</option>
      {meta.pipelines.map((p) => (
        <optgroup key={p.id} label={p.name}>
          {p.statuses.map((s) => (
            <option key={s.id} value={`${p.id}:${s.id}`}>
              {s.name}
            </option>
          ))}
        </optgroup>
      ))}
    </select>
  );
}

function valid(conf: DialSettings): boolean {
  return conf.call_days.length > 0 && conf.call_from < conf.call_to && conf.max_attempts >= 1 && conf.retry_minutes >= 1;
}

/** The account's calling rules; only an admin changes them. */
export function SettingsTab({ api, meta }: { api: Api; meta: Meta }) {
  const [conf, setConf] = useState<DialSettings | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    api.settings().then(
      (r) => setConf(r.settings),
      () => setError(t("common.error")),
    );
  }, []);
  if (!conf) return <p class="ld-muted">{error ?? t("common.loading")}</p>;
  const ro = !meta.is_admin;
  const set = (patch: Partial<DialSettings>) => {
    setSaved(false);
    setConf({ ...conf, ...patch });
  };
  const num = (key: "max_attempts" | "retry_minutes" | "ring_seconds") => (e: Event) =>
    set({ [key]: Math.max(0, Math.round(Number((e.target as HTMLInputElement).value) || 0)) } as Partial<DialSettings>);

  async function save() {
    if (!conf || !valid(conf)) return setError(t("settings.bad"));
    setBusy(true);
    setError(null);
    try {
      setConf((await api.saveSettings(conf)).settings);
      setSaved(true);
    } catch {
      setError(t("settings.bad"));
    } finally {
      setBusy(false);
    }
  }

  const users = meta.users.filter((u) => u.active);
  return (
    <div class="ld-stack ld-editor" data-tab-body="settings">
      {ro && <p class="ld-banner">{t("common.admin_only")}</p>}
      <fieldset class="ld-card" disabled={ro}>
        <span class="ld-label">{t("settings.hours")}</span>
        <p class="ld-hint">{t("settings.hours_hint")}</p>
        <div class="ld-chips">
          {[1, 2, 3, 4, 5, 6, 7].map((d) => (
            <label class="ld-check" key={d} data-day={d}>
              <input
                type="checkbox"
                checked={conf.call_days.includes(d)}
                onChange={() =>
                  set({
                    call_days: conf.call_days.includes(d)
                      ? conf.call_days.filter((x) => x !== d)
                      : [...conf.call_days, d].sort(),
                  })
                }
              />
              {t(`day.${d}` as TextKey)}
            </label>
          ))}
        </div>
        <div class="ld-row">
          <label class="ld-field">
            <span class="ld-label">{t("settings.from")}</span>
            <input class="ld-input" type="time" value={conf.call_from} onInput={(e) => set({ call_from: (e.target as HTMLInputElement).value })} />
          </label>
          <label class="ld-field">
            <span class="ld-label">{t("settings.to")}</span>
            <input class="ld-input" type="time" value={conf.call_to} onInput={(e) => set({ call_to: (e.target as HTMLInputElement).value })} />
          </label>
          <label class="ld-field">
            <span class="ld-label">{t("settings.timezone")}</span>
            <input class="ld-input" value={conf.timezone} onInput={(e) => set({ timezone: (e.target as HTMLInputElement).value })} />
          </label>
        </div>
      </fieldset>
      <fieldset class="ld-card" disabled={ro}>
        <div class="ld-row">
          <label class="ld-field">
            <span class="ld-label">{t("settings.attempts")}</span>
            <input class="ld-input" type="number" min={1} max={20} value={conf.max_attempts} onInput={num("max_attempts")} data-field="max_attempts" />
          </label>
          <label class="ld-field">
            <span class="ld-label">{t("settings.retry")}</span>
            <input class="ld-input" type="number" min={1} value={conf.retry_minutes} onInput={num("retry_minutes")} />
          </label>
        </div>
        <label class="ld-field">
          <span class="ld-label">{t("settings.no_answer_stage")}</span>
          <StagePick
            meta={meta}
            value={stageValue(conf.no_answer_pipeline_id, conf.no_answer_status_id)}
            onChange={(p, s) => set({ no_answer_pipeline_id: p, no_answer_status_id: s })}
          />
        </label>
        <label class="ld-radio">
          <input type="checkbox" checked={conf.no_answer_note} onChange={() => set({ no_answer_note: !conf.no_answer_note })} />
          <span>{t("settings.note")}</span>
        </label>
        <label class="ld-field">
          <span class="ld-label">{t("settings.answered_stage")}</span>
          <StagePick
            meta={meta}
            value={stageValue(conf.answered_pipeline_id, conf.answered_status_id)}
            onChange={(p, s) => set({ answered_pipeline_id: p, answered_status_id: s })}
          />
        </label>
      </fieldset>
      <fieldset class="ld-card" disabled={ro}>
        <span class="ld-label">{t("settings.scope")}</span>
        {(["own", "all"] as const).map((v) => (
          <label class="ld-radio" key={v}>
            <input type="radio" name="scope" checked={conf.scope === v} onChange={() => set({ scope: v })} />
            <span>{t(`settings.scope.${v}`)}</span>
          </label>
        ))}
        {conf.scope === "all" && (
          <label class="ld-radio ld-indent">
            <input type="checkbox" checked={conf.take_over} onChange={() => set({ take_over: !conf.take_over })} />
            <span>{t("settings.take_over")}</span>
          </label>
        )}
        <span class="ld-label">{t("settings.order")}</span>
        {(["new", "old"] as const).map((v) => (
          <label class="ld-radio" key={v}>
            <input type="radio" name="order" checked={conf.order === v} onChange={() => set({ order: v })} />
            <span>{t(`settings.order.${v}`)}</span>
          </label>
        ))}
        <span class="ld-label">{t("settings.users")}</span>
        <p class="ld-hint">{t("settings.users_hint")}</p>
        <div class="ld-chips">
          {users.map((u) => (
            <label class="ld-check" key={u.id} data-user={u.id}>
              <input
                type="checkbox"
                checked={conf.user_ids.includes(u.id)}
                onChange={() =>
                  set({
                    user_ids: conf.user_ids.includes(u.id) ? conf.user_ids.filter((x) => x !== u.id) : [...conf.user_ids, u.id],
                  })
                }
              />
              {u.name}
            </label>
          ))}
        </div>
        <label class="ld-field">
          <span class="ld-label">{t("settings.ring")}</span>
          <input class="ld-input" type="number" min={15} max={300} value={conf.ring_seconds} onInput={num("ring_seconds")} />
        </label>
        <label class="ld-field">
          <span class="ld-label">{t("settings.phone_system")}</span>
          <input
            class="ld-input"
            type="text"
            maxLength={40}
            autoComplete="off"
            placeholder="UTeL"
            value={conf.phone_system}
            onInput={(e) => set({ phone_system: (e.target as HTMLInputElement).value })}
            data-field="phone_system"
          />
          <span class="ld-hint">{t("settings.phone_system_hint")}</span>
        </label>
      </fieldset>
      {error && <p class="ld-error">{error}</p>}
      {!ro && (
        <div class="ld-actions">
          <button type="button" class="ld-btn ld-btn--primary" data-action="save" disabled={busy} onClick={() => void save()}>
            {t("common.save")}
          </button>
          {saved && <span class="ld-muted">{t("common.saved")}</span>}
        </div>
      )}
    </div>
  );
}
