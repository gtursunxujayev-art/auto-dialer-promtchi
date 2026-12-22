/** The calling run in the manager's browser: asks the server for the next lead, opens its card,
 * presses the phone system's call button, waits for the result and goes on to the next lead.
 *
 * The run lives on the server; this only drives it. A page reload picks it up again (the lead
 * being called is kept in sessionStorage). With amoCRM open in several tabs only one tab drives
 * the run (a lock in localStorage); the others show it.
 */

import { ApiError, type Api, type Call, type NextLead, type Pick, type Run, type Stage, type Waiting } from "./api";
import { getLang } from "./i18n";
import { onLeadCard, openLead, pressCall, waitFor, type How } from "./phone";
import { utelEndedCall } from "./utel";

export type Phase =
  | "idle" // no run
  | "loading" // asking for the next lead
  | "waiting" // nothing to call now (see `waiting`)
  | "ready" // a lead is taken: press Call (after a reload elsewhere than its card)
  | "calling" // the call is on: waiting for its result
  | "result" // not answered: the next lead comes in a few seconds
  | "talking" // answered: the manager presses Next when done
  | "other_tab" // another tab drives the run
  | "error";

export interface DialState {
  phase: Phase;
  run: Run | null;
  offer: NextLead | null;
  call: Call | null;
  waiting: Waiting | null;
  how: How | null;
  /** Seconds since the call started (for the "tell the result" buttons). */
  callSeconds: number;
  error: string | null;
  /** Calls and answered calls in this run (this tab). */
  done: { calls: number; answered: number };
  /** After this many seconds of a call with no result the manager is asked (admin setting). */
  ringSeconds: number;
  /** The phone system to press when a number offers several (admin setting). */
  phoneSystem: string;
}

const OFFER_KEY = "promtchi-autodial-offer";
const TAB_KEY = "promtchi-autodial-tab";
const POLL_MS = 5000;
const NEXT_AFTER_MS = 4000;
/** How long the phone system's record may take after its phone in the page showed the call end;
 * then that phone's own result is taken (UTeL writes no record for some calls). */
const RECORD_GRACE_MS = 20_000;
const PING_MS = 60_000;
const TAB_STALE_MS = 15_000;
const MAX_WAIT_MS = 5 * 60_000;

export interface Env {
  doc: Document;
  win: Window;
  now: () => number;
  setTimeout: (fn: () => void, ms: number) => number;
  clearTimeout: (id: number) => void;
}

const browserEnv = (): Env => ({
  doc: document,
  win: window,
  now: () => Date.now(),
  setTimeout: (fn, ms) => window.setTimeout(fn, ms),
  clearTimeout: (id) => window.clearTimeout(id),
});

function code(err: unknown): string {
  return err instanceof ApiError ? err.code : "network";
}

export class Dialer {
  state: DialState = {
    phase: "idle",
    run: null,
    offer: null,
    call: null,
    waiting: null,
    how: null,
    callSeconds: 0,
    error: null,
    done: { calls: 0, answered: 0 },
    ringSeconds: 45,
    phoneSystem: "",
  };
  private listeners = new Set<(s: DialState) => void>();
  private timer: number | undefined;
  private pingTimer: number | undefined;
  private tabTimer: number | undefined;
  private readonly tabId = Math.random().toString(36).slice(2);
  private env: Env;

  constructor(
    private api: Api,
    env?: Env,
  ) {
    this.env = env ?? browserEnv();
  }

  subscribe(fn: (s: DialState) => void): () => void {
    this.listeners.add(fn);
    fn(this.state);
    return () => this.listeners.delete(fn);
  }

  private set(patch: Partial<DialState>): void {
    this.state = { ...this.state, ...patch };
    for (const fn of this.listeners) fn(this.state);
  }

  private later(fn: () => void, ms: number): void {
    if (this.timer !== undefined) this.env.clearTimeout(this.timer);
    this.timer = this.env.setTimeout(() => {
      this.timer = undefined;
      fn();
    }, ms);
  }

  private stopTimers(): void {
    if (this.timer !== undefined) this.env.clearTimeout(this.timer);
    if (this.pingTimer !== undefined) this.env.clearTimeout(this.pingTimer);
    if (this.tabTimer !== undefined) this.env.clearTimeout(this.tabTimer);
    this.timer = this.pingTimer = this.tabTimer = undefined;
  }

  private loadRing(): void {
    this.api.settings().then(
      (r) => this.set({ ringSeconds: r.settings.ring_seconds, phoneSystem: r.settings.phone_system ?? "" }),
      () => undefined,
    );
  }

  // --- one driving tab ---------------------------------------------------------------------

  private storage(): Storage | null {
    try {
      return this.env.win.localStorage;
    } catch {
      return null;
    }
  }

  /** True when this tab drives the run (it holds the lock, or the lock went stale). */
  private claimTab(): boolean {
    const store = this.storage();
    if (!store) return true;
    try {
      const held = JSON.parse(store.getItem(TAB_KEY) ?? "null") as { id: string; at: number } | null;
      if (held && held.id !== this.tabId && this.env.now() - held.at < TAB_STALE_MS) return false;
      store.setItem(TAB_KEY, JSON.stringify({ id: this.tabId, at: this.env.now() }));
      return true;
    } catch {
      return true;
    }
  }

  private releaseTab(): void {
    const store = this.storage();
    try {
      const held = JSON.parse(store?.getItem(TAB_KEY) ?? "null") as { id: string } | null;
      if (held?.id === this.tabId) store?.removeItem(TAB_KEY);
    } catch {
      // nothing to free
    }
  }

  private keepTab(): void {
    this.tabTimer = this.env.setTimeout(() => {
      if (!this.state.run) return;
      if (!this.claimTab()) {
        if (this.timer !== undefined) this.env.clearTimeout(this.timer);
        this.timer = undefined;
        this.set({ phase: "other_tab" });
      }
      this.keepTab();
    }, 5000);
  }

  private keepAlive(): void {
    this.pingTimer = this.env.setTimeout(async () => {
      const run = this.state.run;
      if (!run) return;
      try {
        await this.api.ping(run.id);
      } catch (err) {
        if (code(err) === "session_ended" || code(err) === "no_session") return this.clear();
      }
      this.keepAlive();
    }, PING_MS);
  }

  // --- the offer kept over a reload ------------------------------------------------------------

  private saveOffer(offer: NextLead | null): void {
    try {
      if (offer && this.state.run) {
        this.env.win.sessionStorage.setItem(OFFER_KEY, JSON.stringify({ run: this.state.run.id, offer }));
      } else this.env.win.sessionStorage.removeItem(OFFER_KEY);
    } catch {
      // not kept: after a reload the manager gets the next lead instead
    }
  }

  private loadOffer(runId: number): NextLead | null {
    try {
      const raw = JSON.parse(this.env.win.sessionStorage.getItem(OFFER_KEY) ?? "null") as {
        run: number;
        offer: NextLead;
      } | null;
      return raw && raw.run === runId ? raw.offer : null;
    } catch {
      return null;
    }
  }

  // --- the run --------------------------------------------------------------------------------

  /** On every page: picks up the manager's open run, if any. */
  async resume(): Promise<void> {
    let current;
    try {
      current = await this.api.current();
    } catch {
      return; // not connected, not paid ...: the widget page tells why
    }
    const run = current.session;
    if (!run) return;
    this.set({ run });
    this.loadRing();
    if (!this.claimTab()) {
      this.set({ phase: "other_tab" });
      this.keepTab();
      return;
    }
    this.keepTab();
    this.keepAlive();
    const offer = this.loadOffer(run.id);
    if (current.call) {
      const matching = offer && offer.lead.id === current.call.lead_id ? offer : null;
      this.set({ offer: matching, call: current.call, phase: "calling" });
      this.poll();
      return;
    }
    if (run.paused) return this.set({ phase: "waiting", waiting: { wait: "paused" } });
    if (offer) {
      if (onLeadCard(offer.lead.id, this.env.win)) return void this.dial(offer);
      return this.set({ offer, phase: "ready" });
    }
    await this.next();
  }

  async begin(stages: Stage[], scope: "own" | "all", pick: Pick = "all"): Promise<void> {
    try {
      const { session } = await this.api.start(stages, scope, pick);
      this.loadRing();
      this.claimTab();
      this.set({ run: session, done: { calls: 0, answered: 0 }, error: null });
      this.keepTab();
      this.keepAlive();
      await this.next();
    } catch (err) {
      this.set({ phase: "error", error: code(err) });
      throw err;
    }
  }

  async next(): Promise<void> {
    const run = this.state.run;
    if (!run) return;
    this.set({ phase: "loading", offer: null, call: null, waiting: null, how: null, error: null });
    this.saveOffer(null);
    let got;
    try {
      got = await this.api.next(run.id);
    } catch (err) {
      if (code(err) === "session_ended" || code(err) === "no_session") return this.clear();
      this.set({ phase: "error", error: code(err) });
      return this.later(() => void this.next(), 30_000);
    }
    if ("wait" in got) {
      this.set({ phase: "waiting", waiting: got });
      const at = got.wait === "hours" ? got.opens_at : got.wait === "retry" ? got.next_at : null;
      if (got.wait === "paused") return;
      const ms = at ? Date.parse(at) - this.env.now() : 60_000;
      return this.later(() => void this.next(), Math.min(Math.max(ms, 5000), MAX_WAIT_MS));
    }
    this.set({ offer: got });
    this.saveOffer(got);
    const how = openLead(got.lead.id, this.env.win);
    if (how === "reload") return; // the page loads the card; `resume` dials there
    await waitFor(() => onLeadCard(got.lead.id, this.env.win) || null, 5000);
    await this.dial(got);
  }

  /** Starts the call to the offered lead: remembered on the server first, then the button. */
  async dial(offer: NextLead | null = this.state.offer): Promise<void> {
    const run = this.state.run;
    if (!run || !offer) return;
    const phone = offer.phones[0];
    let call: Call;
    try {
      call = (
        await this.api.startCall({ session_id: run.id, lead_id: offer.lead.id, contact_id: offer.contact.id, phone })
      ).call;
    } catch (err) {
      return this.set({ phase: "error", error: code(err) });
    }
    this.set({ offer, call, phase: "calling", callSeconds: 0 });
    if (!onLeadCard(offer.lead.id, this.env.win)) openLead(offer.lead.id, this.env.win);
    const how = await pressCall(this.env.doc, phone, 8000, this.state.phoneSystem);
    this.set({ how });
    void this.api.setHow(call.id, how).catch(() => undefined);
    this.poll();
  }

  private poll(): void {
    this.later(async () => {
      const call = this.state.call;
      if (!call || this.state.phase !== "calling") return;
      const started = Date.parse(call.started_at);
      this.set({ callSeconds: Math.max(0, Math.round((this.env.now() - started) / 1000)) });
      try {
        const fresh = (await this.api.checkCall(call.id, getLang())).call;
        if (fresh.result !== "pending") return this.finished(fresh);
      } catch {
        // a missed check: the next one comes
      }
      const ended = utelEndedCall(this.env.win, this.state.offer?.phones[0] ?? call.phone_tail, started);
      if (ended && this.env.now() - ended.endedAt >= RECORD_GRACE_MS && this.state.call?.id === call.id) {
        try {
          const result = ended.answered ? "answered" : "no_answer";
          const done = await this.api.setResult(call.id, result, getLang(), "phone", ended.talkSeconds);
          return this.finished(done.call);
        } catch {
          // the next round tries again
        }
      }
      this.poll();
    }, POLL_MS);
  }

  /** The manager tells how the call ended (the phone system wrote nothing yet). */
  async tell(result: "answered" | "no_answer" | "busy" | "failed"): Promise<void> {
    const call = this.state.call;
    if (!call) return;
    try {
      this.finished((await this.api.setResult(call.id, result, getLang())).call);
    } catch (err) {
      this.set({ error: code(err) });
    }
  }

  private finished(call: Call): void {
    const done = {
      calls: this.state.done.calls + 1,
      answered: this.state.done.answered + (call.result === "answered" ? 1 : 0),
    };
    this.saveOffer(null);
    if (call.result === "answered") return this.set({ call, done, phase: "talking" });
    this.set({ call, done, phase: "result" });
    if (!this.state.run?.paused) this.later(() => void this.next(), NEXT_AFTER_MS);
  }

  /** Skips the offered lead without calling it (it comes back later, not counted as a try). */
  async skip(): Promise<void> {
    const run = this.state.run;
    const offer = this.state.offer;
    if (!run || !offer || this.state.call?.result === "pending") return;
    try {
      await this.api.skip(run.id, offer.lead.id);
    } catch {
      // the lock runs out by itself
    }
    await this.next();
  }

  async pause(paused: boolean): Promise<void> {
    const run = this.state.run;
    if (!run) return;
    try {
      const { session } = await this.api.ping(run.id, paused);
      this.set({ run: session });
    } catch (err) {
      return this.set({ error: code(err) });
    }
    if (paused) {
      if (this.state.phase !== "calling" && this.state.phase !== "talking") {
        if (this.timer !== undefined) this.env.clearTimeout(this.timer);
        this.timer = undefined;
        if (this.state.offer && !this.state.call) await this.api.skip(run.id, this.state.offer.lead.id).catch(() => undefined);
        this.saveOffer(null);
        this.set({ phase: "waiting", waiting: { wait: "paused" }, offer: null });
      }
      return;
    }
    if (this.state.phase === "waiting" || this.state.phase === "result") await this.next();
  }

  async stop(): Promise<void> {
    const run = this.state.run;
    if (run) await this.api.stop(run.id).catch(() => undefined);
    this.clear();
  }

  /** Another tab's run: take it over here. */
  async takeOver(): Promise<void> {
    try {
      this.storage()?.removeItem(TAB_KEY);
    } catch {
      // nothing held
    }
    this.stopTimers();
    await this.resume();
  }

  private clear(): void {
    this.stopTimers();
    this.saveOffer(null);
    this.releaseTab();
    this.set({ phase: "idle", run: null, offer: null, call: null, waiting: null, how: null, error: null });
  }
}
