import { render } from "preact";
import { useEffect, useState } from "preact/hooks";
import type { Api } from "../lib/api";
import type { DialState, Dialer } from "../lib/dialer";
import { getLang, t, type TextKey } from "../lib/i18n";
import { errorText } from "./CallTab";
import { Launcher } from "./Launcher";

const PANEL_ID = "promtchi-autodial-panel";

function when(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const p = (n: number) => String(n).padStart(2, "0");
  const today = new Date();
  const day = d.toDateString() === today.toDateString() ? "" : `${p(d.getDate())}.${p(d.getMonth() + 1)} `;
  return `${day}${p(d.getHours())}:${p(d.getMinutes())}`;
}

function waitingText(s: DialState): string {
  const w = s.waiting;
  if (!w) return "";
  if (w.wait === "hours") return w.opens_at ? t("dial.wait.hours", { date: when(w.opens_at) }) : t("dial.wait.hours_never");
  if (w.wait === "retry") return t("dial.wait.retry", { date: when(w.next_at) });
  return t(`dial.wait.${w.wait}` as TextKey);
}

const RESULT_KEYS: Record<string, TextKey> = {
  no_answer: "dial.result.no_answer",
  busy: "dial.result.busy",
  failed: "dial.result.failed",
  unknown: "dial.result.unknown",
};

/** The calling panel in the bottom corner of every amoCRM page while a run is open. */
export function DialerPanel({ dialer, api }: { dialer: Dialer; api?: Api }) {
  const [s, setS] = useState<DialState>(dialer.state);
  const [small, setSmall] = useState(false);
  useEffect(() => dialer.subscribe(setS), [dialer]);
  // No run: the round button that starts one from any page.
  if (s.phase === "idle" || !s.run) return api ? <Launcher api={api} dialer={dialer} /> : null;
  const paused = s.run.paused;
  const offer = s.offer;
  const btn = (label: TextKey, action: () => void, kind = "", data = "") => (
    <button type="button" class={`ld-btn ld-btn--small ${kind}`} data-action={data || label} onClick={action}>
      {t(label)}
    </button>
  );
  return (
    <div class="ld-root ld-dialer" data-phase={s.phase} data-lang={getLang()}>
      <div class="ld-dialer__head">
        <strong>{t("dial.title")}</strong>
        <span class="ld-muted">{t("dial.done", s.done)}</span>
        <button type="button" class="ld-link" aria-label="toggle" onClick={() => setSmall(!small)}>
          {small ? "▴" : "▾"}
        </button>
      </div>
      {!small && (
        <div class="ld-dialer__body">
          {offer && (
            <div class="ld-dialer__lead" data-lead={offer.lead.id}>
              <a href={`/leads/detail/${offer.lead.id}`}>{offer.lead.name || `#${offer.lead.id}`}</a>
              <div class="ld-muted">
                {offer.contact.name} · {offer.phones[0]}
              </div>
              <div class="ld-hint">{t("dial.attempt", { n: offer.attempt, max: offer.max_attempts })}</div>
            </div>
          )}
          {s.phase === "loading" && <p class="ld-muted">{t("dial.loading")}</p>}
          {s.phase === "waiting" && <p class="ld-muted" data-wait={s.waiting?.wait}>{waitingText(s)}</p>}
          {s.phase === "other_tab" && <p class="ld-muted">{t("dial.other_tab")}</p>}
          {s.phase === "calling" && (
            <>
              <p class="ld-dialer__status">{t("dial.calling")}</p>
              {s.how === "manual" && <p class="ld-hint" data-manual>{t("dial.manual")}</p>}
              {s.how === "no_line" && <p class="ld-hint" data-no-line>{t("dial.no_line")}</p>}
              {(s.how === "manual" || s.how === "no_line" || s.callSeconds >= s.ringSeconds) && (
                <div data-tell>
                  <p class="ld-hint">{t("dial.tell")}</p>
                  <div class="ld-actions">
                    {btn("dial.answered", () => void dialer.tell("answered"), "ld-btn--primary")}
                    {btn("dial.no_answer", () => void dialer.tell("no_answer"))}
                    {btn("dial.busy", () => void dialer.tell("busy"))}
                  </div>
                </div>
              )}
            </>
          )}
          {s.phase === "talking" && <p class="ld-dialer__status ld-dialer__status--ok">{t("dial.talking")}</p>}
          {s.phase === "result" && s.call && (
            <p class="ld-dialer__status">
              {t(RESULT_KEYS[s.call.result] ?? "dial.result.unknown")}. {paused ? "" : t("dial.next_soon")}
            </p>
          )}
          {s.error && <p class="ld-error">{errorText(s.error)}</p>}
          <div class="ld-actions">
            {s.phase === "ready" && btn("dial.call", () => void dialer.dial(), "ld-btn--primary")}
            {(s.phase === "talking" || s.phase === "result" || s.phase === "error") &&
              btn("dial.next", () => void dialer.next(), "ld-btn--primary")}
            {s.phase === "ready" && btn("dial.skip", () => void dialer.skip())}
            {s.phase === "other_tab"
              ? btn("dial.take_over", () => void dialer.takeOver(), "ld-btn--primary")
              : btn(paused ? "dial.resume" : "dial.pause", () => void dialer.pause(!paused), "", paused ? "resume" : "pause")}
            {btn("dial.stop", () => void dialer.stop(), "ld-btn--danger", "stop")}
          </div>
        </div>
      )}
    </div>
  );
}

/** Puts the panel on the page once (it survives amoCRM's page changes: it sits on body). */
export function mountPanel(dialer: Dialer, doc: Document = document, api?: Api): void {
  if (doc.getElementById(PANEL_ID)) return;
  const host = doc.createElement("div");
  host.id = PANEL_ID;
  doc.body.appendChild(host);
  render(<DialerPanel dialer={dialer} api={api} />, host);
}
