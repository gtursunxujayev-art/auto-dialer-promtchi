/** UTeL's phone in the page: how a call it placed ended.
 *
 * UTeL places calls from the browser (its SIP phone) and keeps the calls of the page in its own
 * store (`window.vue` is its Vue app, the "amoCalls" store lists finished calls). It usually writes
 * a call record to amoCRM, which the server reads; for some calls it writes none (seen live on
 * najotnur01, 2026-12-22: an unanswered call of 18 s left no record). Then this tells the result. */

import { tail9 } from "./phone";

export interface EndedCall {
  answered: boolean;
  talkSeconds: number;
  endedAt: number;
}

interface UtelCall {
  direction?: string;
  number?: string;
  startTime?: string | Date;
  endTime?: string | Date | null;
  talkDuration?: number;
}

function stamp(value: string | Date | null | undefined): number {
  if (!value) return NaN;
  return value instanceof Date ? value.getTime() : Date.parse(value);
}

/** The outgoing call to `tail` that UTeL started after `sinceMs` and has ended, if any. */
export function utelEndedCall(win: unknown, tail: string, sinceMs: number): EndedCall | null {
  try {
    const app = (win as { vue?: { config?: { globalProperties?: { $pinia?: { _s?: Map<string, unknown> } } } } })
      .vue;
    const store = app?.config?.globalProperties?.$pinia?._s?.get("amoCalls") as { calls?: UtelCall[] } | undefined;
    const calls = Array.isArray(store?.calls) ? store.calls : [];
    const want = tail9(tail);
    for (const call of calls) {
      if (call.direction && call.direction !== "outgoing") continue;
      // `tail`: the number called (or its last digits): UTeL keeps it as dialed.
      if (!call.number || !want || !tail9(call.number).endsWith(want)) continue;
      const started = stamp(call.startTime);
      const ended = stamp(call.endTime);
      if (!(started >= sinceMs - 5000) || Number.isNaN(ended)) continue;
      const talk = Math.max(0, Math.round(Number(call.talkDuration) || 0));
      return { answered: talk > 0, talkSeconds: talk, endedAt: ended };
    }
  } catch {
    // UTeL changed its page: the server's record and the manager's buttons still work
  }
  return null;
}
