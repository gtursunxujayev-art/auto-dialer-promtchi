import { render } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
import { ApiError, type Api, type Offer, type Pulse } from "../lib/api";
import { t, type TextKey } from "../lib/i18n";
import { fmtMoney } from "./Notice";

// On every amoCRM page the widget checks in with the service (`pulse`): that is how a rule knows
// who has amoCRM open. The answer carries the leads waiting for this rep's accept (a card with a
// timer and a sound) and, when a rule the rep is in needs it, the rep's own "taking leads" switch.

export const LAYER_ID = "autodial-pulse";
/** Without an answer (not connected, network) the widget asks again this rarely. */
export const RETRY_S = 300;
/** Coming back to the tab asks at once when the last check is older than this. */
export const VISIBLE_GAP_MS = 5000;

type Outcome = "accepted" | "taken" | "expired" | "declined" | "error";

/** A short two-tone chime (no sound file: Web Audio). Silent where the browser does not allow
 * it yet (no click on the page so far). */
export function chime(): void {
  try {
    const Ctx = (globalThis as { AudioContext?: typeof AudioContext }).AudioContext;
    if (!Ctx) return;
    const ctx = new Ctx();
    [880, 1320].forEach((freq, i) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.frequency.value = freq;
      gain.gain.value = 0.15;
      osc.connect(gain);
      gain.connect(ctx.destination);
      const at = ctx.currentTime + i * 0.18;
      osc.start(at);
      osc.stop(at + 0.15);
    });
    setTimeout(() => void ctx.close().catch(() => undefined), 1000);
  } catch {
    // no sound: the card still shows
  }
}

function clock(seconds: number): string {
  const s = Math.max(0, Math.ceil(seconds));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
}

export function OfferCard({
  offer,
  receivedAt,
  now,
  outcome,
  busy,
  onAnswer,
}: {
  offer: Offer;
  receivedAt: number;
  now: number;
  outcome?: Outcome;
  busy: boolean;
  onAnswer: (accept: boolean) => void;
}) {
  const left = offer.seconds_left - Math.max(0, now - receivedAt) / 1000;
  const over = left <= 0 && !outcome;
  return (
    <div class="ld-offer" role="alertdialog" data-offer={offer.id} aria-labelledby={`ld-offer-${offer.id}`}>
      <div class="ld-offer__head">
        <b id={`ld-offer-${offer.id}`}>{t("offer.title")}</b>
        {!outcome && !over && <span class="ld-offer__timer" data-timer>{clock(left)}</span>}
      </div>
      <div class="ld-offer__lead">{offer.lead_name || `#${offer.lead_id}`}</div>
      {offer.price ? <div class="ld-muted">{t("offer.price", { price: fmtMoney(offer.price) })}</div> : null}
      <div class="ld-muted">{t("offer.rule", { rule: offer.rule_name })}</div>
      {outcome || over ? (
        <p class={`ld-offer__result ld-offer__result--${outcome ?? "expired"}`} data-outcome={outcome ?? "expired"}>
          {t(`offer.result.${outcome ?? "expired"}` as TextKey)}
          {outcome === "accepted" && (
            <>
              {" "}
              <a href={`/leads/detail/${offer.lead_id}`}>{t("offer.open")}</a>
            </>
          )}
        </p>
      ) : (
        <div class="ld-notice__actions">
          <button type="button" class="ld-btn" data-action="decline" disabled={busy} onClick={() => onAnswer(false)}>
            {t("offer.decline")}
          </button>
          <button type="button" class="ld-btn ld-btn--primary" data-action="accept" disabled={busy} onClick={() => onAnswer(true)}>
            {t("offer.accept")}
          </button>
        </div>
      )}
    </div>
  );
}

export function AwaySwitch({ away, busy, onToggle }: { away: boolean; busy: boolean; onToggle: () => void }) {
  return (
    <button
      type="button"
      class={`ld-away${away ? " ld-away--off" : ""}`}
      data-action="away"
      aria-pressed={!away}
      disabled={busy}
      title={t(away ? "away.turn_on" : "away.turn_off")}
      onClick={onToggle}
    >
      <span class="ld-away__dot" />
      {t(away ? "away.off" : "away.on")}
    </button>
  );
}

interface Shown {
  offer: Offer;
  receivedAt: number;
  outcome?: Outcome;
  /** When a settled card leaves the screen. */
  until?: number;
}

/** How long a settled card (accepted, taken ...) stays on screen. */
const SETTLED_MS = 6000;

export function PulseRoot({
  api,
  doc = document,
  sound = chime,
}: {
  api: Api;
  doc?: Document;
  sound?: () => void;
}) {
  const [shown, setShown] = useState<Shown[]>([]);
  const [now, setNow] = useState(Date.now());
  const [away, setAwayState] = useState(false);
  const [showSwitch, setShowSwitch] = useState(false);
  const [busy, setBusy] = useState<number | "away" | null>(null);
  const last = useRef(0);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const known = useRef(new Set<number>());
  // Answered here: an older check-in still listing it does not bring the buttons back.
  const answered = useRef(new Set<number>());

  function merge(pulse: Pulse): void {
    const at = Date.now();
    const fresh = pulse.offers.filter((offer) => !known.current.has(offer.id));
    fresh.forEach((offer) => known.current.add(offer.id));
    const open = pulse.offers.filter((offer) => !answered.current.has(offer.id)).map((offer) => ({ offer, receivedAt: at }));
    setShown((prev) => {
      // Answered cards stay a few seconds with their result; an unanswered one whose time ran
      // out stays a few seconds with "time is up".
      const kept = prev.filter((s) => {
        if (open.some((o) => o.offer.id === s.offer.id)) return false;
        if (s.outcome) return (s.until ?? 0) > at;
        const left = s.offer.seconds_left * 1000 - (at - s.receivedAt);
        return left <= 0 && left > -SETTLED_MS;
      });
      return [...kept, ...open];
    });
    if (fresh.length) sound();
  }

  async function tick(): Promise<void> {
    clearTimeout(timer.current);
    let next = RETRY_S;
    try {
      const pulse = await api.pulse();
      last.current = Date.now();
      next = Math.max(5, pulse.poll_seconds);
      setAwayState(pulse.away);
      setShowSwitch(pulse.switch);
      merge(pulse);
    } catch {
      // not connected or no network: ask again later
    }
    timer.current = setTimeout(() => void tick(), next * 1000);
  }

  useEffect(() => {
    void tick();
    const seconds = setInterval(() => setNow(Date.now()), 1000);
    const onVisible = () => {
      if (doc.visibilityState === "visible" && Date.now() - last.current > VISIBLE_GAP_MS) void tick();
    };
    doc.addEventListener("visibilitychange", onVisible);
    return () => {
      clearTimeout(timer.current);
      clearInterval(seconds);
      doc.removeEventListener("visibilitychange", onVisible);
    };
  }, []);

  async function answer(offer: Offer, accept: boolean): Promise<void> {
    setBusy(offer.id);
    answered.current.add(offer.id);
    let outcome: Outcome;
    try {
      const result = await api[accept ? "acceptOffer" : "declineOffer"](offer.id);
      outcome = result.result === "accepted" ? "accepted" : "declined";
    } catch (err) {
      const code = err instanceof ApiError ? err.code : "";
      outcome = code === "taken" || code === "gone" ? "taken" : code === "expired" ? "expired" : "error";
    }
    setBusy(null);
    if (outcome === "error") answered.current.delete(offer.id);
    const until = Date.now() + (outcome === "declined" ? 0 : SETTLED_MS);
    setShown((prev) =>
      prev
        .map((s) => (s.offer.id === offer.id ? { ...s, outcome, until } : s))
        .filter((s) => !s.outcome || (s.until ?? 0) > Date.now()),
    );
  }

  async function toggleAway(): Promise<void> {
    setBusy("away");
    try {
      const result = await api.setAway(!away);
      setAwayState(result.away);
    } catch {
      // unchanged; the next check shows the stored state
    }
    setBusy(null);
  }

  const cards = shown.filter((s) => {
    if (s.outcome) return (s.until ?? 0) > now;
    // an unanswered card whose time ran out stays a few seconds with "time is up"
    return s.offer.seconds_left * 1000 - (now - s.receivedAt) > -SETTLED_MS;
  });
  if (!cards.length && !showSwitch) return null;
  return (
    <div class="ld-root ld-pulse">
      {cards.length > 0 && (
        <div class="ld-offers">
          {cards.map((s) => (
            <OfferCard
              key={s.offer.id}
              offer={s.offer}
              receivedAt={s.receivedAt}
              now={now}
              outcome={s.outcome}
              busy={busy === s.offer.id}
              onAnswer={(accept) => void answer(s.offer, accept)}
            />
          ))}
        </div>
      )}
      {showSwitch && <AwaySwitch away={away} busy={busy === "away"} onToggle={() => void toggleAway()} />}
    </div>
  );
}

/** On any amoCRM page: mount the check-in loop once per page load. */
export function startPulse(api: Api, doc: Document = document): boolean {
  if (doc.getElementById(LAYER_ID)) return false;
  const layer = doc.createElement("div");
  layer.id = LAYER_ID;
  doc.body.appendChild(layer);
  render(<PulseRoot api={api} doc={doc} />, layer);
  return true;
}
