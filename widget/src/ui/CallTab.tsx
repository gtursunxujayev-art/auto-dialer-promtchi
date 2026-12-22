import { PickField, savedPick } from "./PickField";
import { useEffect, useState } from "preact/hooks";
import type { Api, DialSettings, Meta, Pick, Stage } from "../lib/api";
import type { DialState, Dialer } from "../lib/dialer";
import { t, type TextKey } from "../lib/i18n";

const STAGES_KEY = "promtchi-autodial-stages";

export function savedStages(): Stage[] {
  try {
    const raw = JSON.parse(globalThis.localStorage?.getItem(STAGES_KEY) ?? "[]");
    return Array.isArray(raw) ? (raw as Stage[]) : [];
  } catch {
    return [];
  }
}

export function keepStages(stages: Stage[]): void {
  try {
    globalThis.localStorage?.setItem(STAGES_KEY, JSON.stringify(stages));
  } catch {
    // not remembered: picked again next time
  }
}

const ERRORS: Record<string, TextKey> = {
  billing_inactive: "dial.err.billing_inactive",
  not_allowed: "dial.err.not_allowed",
  lead_not_taken: "dial.err.lead_not_taken",
  call_in_progress: "dial.err.call_in_progress",
};

/** The server's refusal code in plain words. */
export function errorText(code: string | null): string {
  return t((code && ERRORS[code]) || "common.error");
}

export function hoursText(conf: DialSettings): string {
  const days =
    conf.call_days.length === 7
      ? `${t("day.1")}–${t("day.7")}`
      : conf.call_days.map((d) => t(`day.${d}` as TextKey)).join(", ");
  return t("start.hours", { days, from: conf.call_from, to: conf.call_to });
}

/** Pick the stages and start calling. Any allowed user can start, not only admins. */
export function CallTab({ api, meta, dialer }: { api: Api; meta: Meta; dialer: Dialer }) {
  const [conf, setConf] = useState<DialSettings | null>(null);
  const [canDial, setCanDial] = useState(true);
  const [picked, setPicked] = useState<Stage[]>(() => savedStages());
  const [scope, setScope] = useState<"own" | "all">("own");
  const [pick, setPick] = useState<Pick>(() => savedPick());
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [state, setState] = useState<DialState>(dialer.state);

  useEffect(() => dialer.subscribe(setState), [dialer]);
  useEffect(() => {
    api.settings().then(
      (r) => {
        setConf(r.settings);
        setCanDial(r.can_dial);
      },
      () => setError(t("common.error")),
    );
  }, []);

  const known = new Set(meta.pipelines.flatMap((p) => p.statuses.map((s) => `${p.id}:${s.id}`)));
  const chosen = picked.filter(([p, s]) => known.has(`${p}:${s}`));
  const isOn = (p: number, s: number) => chosen.some(([a, b]) => a === p && b === s);
  function toggle(p: number, s: number) {
    const next: Stage[] = isOn(p, s) ? chosen.filter(([a, b]) => !(a === p && b === s)) : [...chosen, [p, s]];
    setPicked(next);
    keepStages(next);
  }

  async function start() {
    if (!chosen.length) return setError(t("start.need_stage"));
    setBusy(true);
    setError(null);
    try {
      await dialer.begin(chosen, scope, pick);
    } catch {
      setError(errorText(dialer.state.error));
    } finally {
      setBusy(false);
    }
  }

  if (!conf) return <p class="ld-muted">{error ?? t("common.loading")}</p>;
  if (!canDial) return <div class="ld-empty">{t("start.not_allowed")}</div>;
  const running = state.run !== null && state.phase !== "idle";
  return (
    <div class="ld-stack" data-tab-body="call">
      <div class="ld-card">
        <h3 class="ld-h3">{t("start.title")}</h3>
        <p class="ld-muted">{t("start.hint")}</p>
        <p class="ld-hint" data-hours>
          {hoursText(conf)}
        </p>
      </div>
      {running ? (
        <div class="ld-banner" data-running>
          <span>{t("start.running")}</span>
          <button type="button" class="ld-btn ld-btn--small ld-btn--danger" onClick={() => void dialer.stop()}>
            {t("dial.stop")}
          </button>
        </div>
      ) : (
        <div class="ld-card">
          <span class="ld-label">{t("start.stages")}</span>
          {meta.pipelines.map((p) => (
            <div class="ld-field" key={p.id}>
              <div class="ld-muted">{p.name}</div>
              <div class="ld-chips">
                {p.statuses
                  .filter((s) => !s.closed)
                  .map((s) => (
                    <label
                      class="ld-check"
                      key={s.id}
                      style={s.color ? { borderLeftColor: s.color } : undefined}
                      data-stage={`${p.id}:${s.id}`}
                    >
                      <input type="checkbox" checked={isOn(p.id, s.id)} onChange={() => toggle(p.id, s.id)} />
                      {s.name}
                    </label>
                  ))}
              </div>
            </div>
          ))}
          <PickField value={pick} onChange={setPick} />
          {(conf.scope === "all" || meta.is_admin) && (
            <div class="ld-field">
              <label class="ld-radio">
                <input type="radio" name="scope" checked={scope === "own"} onChange={() => setScope("own")} />
                <span>{t("start.own")}</span>
              </label>
              <label class="ld-radio">
                <input type="radio" name="scope" checked={scope === "all"} onChange={() => setScope("all")} />
                <span>{t("start.all")}</span>
              </label>
            </div>
          )}
          {error && <p class="ld-error">{error}</p>}
          <button type="button" class="ld-btn ld-btn--primary" data-action="start" disabled={busy} onClick={() => void start()}>
            {t("start.button")}
          </button>
        </div>
      )}
    </div>
  );
}
