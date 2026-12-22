import { PickField, savedPick } from "./PickField";
import { useEffect, useState } from "preact/hooks";
import type { Api, DialSettings, Meta, Pick, Stage } from "../lib/api";
import type { Dialer } from "../lib/dialer";
import { getLang, t } from "../lib/i18n";
import { errorText, hoursText, keepStages, savedStages } from "./CallTab";

const PIPELINE_KEY = "promtchi-autodial-pipeline";

/** The pipeline the manager is looking at: the leads board (/leads/pipeline/<id>), else the
 * pipeline picked last time, else the first one. */
export function pipelineNow(meta: Meta, path: string, saved: string | null): number | null {
  const ids = meta.pipelines.map((p) => p.id);
  const fromPath = Number(/\/leads\/pipeline\/(\d+)/.exec(path)?.[1]);
  if (ids.includes(fromPath)) return fromPath;
  const last = Number(saved);
  if (ids.includes(last)) return last;
  return ids[0] ?? null;
}

function savedPipeline(): string | null {
  try {
    return globalThis.localStorage?.getItem(PIPELINE_KEY) ?? null;
  } catch {
    return null;
  }
}

function keepPipeline(id: number): void {
  try {
    globalThis.localStorage?.setItem(PIPELINE_KEY, String(id));
  } catch {
    // picked again next time
  }
}

let loaded: Promise<{ conf: DialSettings; canDial: boolean; meta: Meta }> | null = null;

/** Settings and pipelines, read once per page load (the server caches amoCRM's pipelines). */
function load(api: Api) {
  loaded =
    loaded ??
    Promise.all([api.settings(), api.meta()]).then(([s, meta]) => ({ conf: s.settings, canDial: s.can_dial, meta }));
  loaded.catch(() => (loaded = null));
  return loaded;
}

/** For tests: forget what was read. */
export function forgetLauncher(): void {
  loaded = null;
}

/** The round Auto-dial button in the corner of every amoCRM page (like the phone systems'
 * own buttons). It opens a small panel: the stages of the pipeline the manager is in, and Start.
 * Calls go out through the phone system's button on the number, so through the manager's own
 * line (UTeL, Sipuni ...). */
export function Launcher({ api, dialer }: { api: Api; dialer: Dialer }) {
  const [open, setOpen] = useState(false);
  const [data, setData] = useState<{ conf: DialSettings; canDial: boolean; meta: Meta } | null>(null);
  const [failed, setFailed] = useState(false);
  const [pipeline, setPipeline] = useState<number | null>(null);
  const [picked, setPicked] = useState<Stage[]>(() => savedStages());
  const [scope, setScope] = useState<"own" | "all">("own");
  const [pick, setPick] = useState<Pick>(() => savedPick());
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!open || data) return;
    setFailed(false);
    load(api).then(
      (got) => {
        setData(got);
        setPipeline(pipelineNow(got.meta, globalThis.location?.pathname ?? "", savedPipeline()));
      },
      () => setFailed(true),
    );
  }, [open]);

  if (!open) {
    return (
      <button
        type="button"
        class="ld-launcher"
        data-action="open-launcher"
        title={t("dial.title")}
        aria-label={t("dial.title")}
        onClick={() => {
          // The board may have changed since the last opening: start from the pipeline shown now.
          if (data) setPipeline(pipelineNow(data.meta, globalThis.location?.pathname ?? "", savedPipeline()));
          setOpen(true);
        }}
      >
        <svg viewBox="0 0 24 24" width="24" height="24" aria-hidden="true">
          <path
            fill="currentColor"
            d="M6.6 10.8a15.1 15.1 0 0 0 6.6 6.6l2.2-2.2a1 1 0 0 1 1-.25 11.4 11.4 0 0 0 3.6.57 1 1 0 0 1 1 1V20a1 1 0 0 1-1 1A17 17 0 0 1 3 4a1 1 0 0 1 1-1h3.5a1 1 0 0 1 1 1c0 1.25.2 2.45.57 3.6a1 1 0 0 1-.25 1z"
          />
        </svg>
      </button>
    );
  }

  const meta = data?.meta;
  const current = meta?.pipelines.find((p) => p.id === pipeline) ?? null;
  const stages = current ? current.statuses.filter((s) => !s.closed) : [];
  const chosen = current ? picked.filter(([p, s]) => p === current.id && stages.some((x) => x.id === s)) : [];
  const isOn = (s: number) => chosen.some(([, b]) => b === s);
  function toggle(s: number) {
    if (!current) return;
    const others = picked.filter(([p]) => p !== current.id);
    const mine = isOn(s) ? chosen.filter(([, b]) => b !== s) : [...chosen, [current.id, s] as Stage];
    const next = [...others, ...mine];
    setPicked(next);
    keepStages(next);
  }
  async function start() {
    if (!chosen.length) return setError(t("start.need_stage"));
    setBusy(true);
    setError(null);
    try {
      await dialer.begin(chosen, scope, pick);
      setOpen(false);
    } catch {
      setError(errorText(dialer.state.error));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div class="ld-root ld-dialer ld-launcher-panel" data-lang={getLang()} data-launcher>
      <div class="ld-dialer__head">
        <strong>{t("dial.title")}</strong>
        <button type="button" class="ld-link" aria-label="close" data-action="close-launcher" onClick={() => setOpen(false)}>
          ✕
        </button>
      </div>
      <div class="ld-dialer__body">
        {!data && <p class="ld-muted">{failed ? t("common.error") : t("common.loading")}</p>}
        {data && !data.canDial && <p class="ld-muted">{t("start.not_allowed")}</p>}
        {data && data.canDial && meta && (
          <>
            <select
              class="ld-input"
              data-field="pipeline"
              value={pipeline ?? ""}
              onChange={(e) => {
                const id = Number((e.target as HTMLSelectElement).value);
                setPipeline(id);
                keepPipeline(id);
              }}
            >
              {meta.pipelines.map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </select>
            <div class="ld-launcher__stages">
              {stages.map((s) => (
                <label
                  class="ld-check"
                  key={s.id}
                  style={s.color ? { borderLeftColor: s.color } : undefined}
                  data-stage={`${current?.id}:${s.id}`}
                >
                  <input type="checkbox" checked={isOn(s.id)} onChange={() => toggle(s.id)} />
                  {s.name}
                </label>
              ))}
            </div>
            <PickField value={pick} onChange={setPick} />
            {(data.conf.scope === "all" || meta.is_admin) && (
              <div class="ld-field">
                <label class="ld-radio">
                  <input type="radio" name="ld-launcher-scope" checked={scope === "own"} onChange={() => setScope("own")} />
                  <span>{t("start.own")}</span>
                </label>
                <label class="ld-radio">
                  <input type="radio" name="ld-launcher-scope" checked={scope === "all"} onChange={() => setScope("all")} />
                  <span>{t("start.all")}</span>
                </label>
              </div>
            )}
            <p class="ld-hint">{hoursText(data.conf)}</p>
            {error && <p class="ld-error">{error}</p>}
            <div class="ld-actions">
              <button
                type="button"
                class="ld-btn ld-btn--primary ld-btn--small"
                data-action="start"
                disabled={busy}
                onClick={() => void start()}
              >
                {t("start.button")}
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
