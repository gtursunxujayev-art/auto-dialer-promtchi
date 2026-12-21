import { render } from "preact";
import { ApiError, type Api, type Notice, type PriceChange } from "../lib/api";
import { getLang, t } from "../lib/i18n";

// On any amoCRM page every user is told when the account's auto-payment failed: one window per
// user for the failure and one more once the widget has stopped, plus an entry in amoCRM's own
// notification bell. A price rise ahead is a window once per user; admins also get it, and a
// payment that went through, in the bell.

/** Kept for older pages: the server is now asked on every page load (see `lastAsked`). */
export const NOTICE_KEY = "promtchi-autodial-notice";
/** Within one page load, amoCRM's own page moves ask again after this long. */
export const ASK_EVERY_MS = 5 * 60 * 1000;
/** When this page load last got an answer (0: not yet). A reload starts again at 0, so pressing
 * F5 always brings what changed; a tab left open asks again every `ASK_EVERY_MS`. */
let lastAsked = 0;
/** Coming back to the amoCRM tab asks again once this long has passed (a payment made in
 * another tab shows without a reload). */
export const FOCUS_GAP_MS = 30 * 1000;
let watching = false;
/** Tests: start as a fresh page load. */
export function resetNoticeClock(): void {
  lastAsked = 0;
  watching = false;
}
/** A failed payment's window, once per user and failure (and once more when the widget stops). */
export const POPUP_KEY = "promtchi-autodial-popup:";
/** What was put in this user's amoCRM bell, once each. */
export const BELL_KEY = "promtchi-autodial-bell:";
const LAYER_ID = "autodial-notice";

// amoCRM's own page objects (no typings): the user and the notification centre.
/* eslint-disable @typescript-eslint/no-explicit-any */
declare const APP: any;

function fmtDay(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(d.getDate())}.${p(d.getMonth() + 1)}.${d.getFullYear()} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

/** A price change is told once per user and browser (localStorage), not every session. */
export const PRICE_KEY = "promtchi-autodial-price:";
function seenStore(): Storage | undefined {
  try {
    return globalThis.localStorage;
  } catch {
    return undefined;
  }
}

/** The amoCRM user of this page ("" when unknown): two users can share a browser. */
function userKey(): string {
  try {
    const id = typeof APP === "undefined" ? undefined : APP?.constant?.("user")?.id;
    return id ? `${id}:` : "";
  } catch {
    return "";
  }
}

/** True the first time `id` is asked for in this browser by this user (and remembers it). */
function firstTime(prefix: string, id: string): boolean {
  const local = seenStore();
  const key = prefix + userKey() + id;
  try {
    if (local?.getItem(key)) return false;
    local?.setItem(key, "1");
  } catch {
    // storage full or blocked: still tell (at worst again later)
  }
  return true;
}

export function fmtMoney(n: number): string {
  return String(Math.round(n)).replace(/\B(?=(\d{3})+(?!\d))/g, " ");
}

export function priceText(change: PriceChange): string {
  return t("price.text", {
    date: fmtDay(change.from).slice(0, 10),
    months: change.period_months,
    old: fmtMoney(change.old_amount_uzs),
    new: fmtMoney(change.new_amount_uzs),
  });
}

export function PriceNotice({ change, onClose }: { change: PriceChange; onClose: () => void }) {
  return (
    <div class="ld-root ld-notice" role="alertdialog" aria-labelledby="autodial-notice-title">
      <h3 class="ld-notice__title" id="autodial-notice-title">
        {t("price.title")}
      </h3>
      <p>{priceText(change)}</p>
      <div class="ld-notice__actions">
        <button type="button" class="ld-btn ld-btn--primary" data-action="price-ok" onClick={onClose}>
          {t("price.ok")}
        </button>
      </div>
    </div>
  );
}

export function PaymentNotice({ notice, onClose }: { notice: Notice; onClose: () => void }) {
  const url = payUrl(notice);
  return (
    <div class="ld-root ld-notice" role="alertdialog" aria-labelledby="autodial-notice-title">
      <h3 class="ld-notice__title" id="autodial-notice-title">
        {t(notice.active ? "notice.title" : "notice.stopped_title")}
      </h3>
      <p>{notice.active ? t("billing.past_due", { date: fmtDay(notice.access_until) }) : t("billing.stopped")}</p>
      {!notice.is_admin && <p class="ld-muted">{t("notice.ask_admin")}</p>}
      <div class="ld-notice__actions">
        <button type="button" class="ld-btn" data-action="notice-later" onClick={onClose}>
          {t("notice.later")}
        </button>
        {url && (
          <a class="ld-btn ld-btn--primary" href={url} target="_blank" rel="noopener" onClick={onClose}>
            {t("billing.renew")}
          </a>
        )}
      </div>
    </div>
  );
}

function payUrl(notice: Notice): string {
  return notice.pay_url ? (notice.pay_url[getLang()] ?? notice.pay_url.ru) : "";
}

/** The failed payment this answer names: `failed:` in the grace days, `stopped:` after them. */
export function failureId(notice: Notice): string {
  const period = notice.paid_until ?? notice.access_until ?? "";
  return `${notice.active ? "failed" : "stopped"}:${period}`;
}

interface BellItem {
  id: string;
  header: string;
  text: string;
  link?: string;
}

/** What this answer puts in the user's amoCRM bell: the failed payment for everyone (only
 * admins can pay), a price rise and a payment that went through for admins. */
export function bellItems(notice: Notice): BellItem[] {
  const items: BellItem[] = [];
  if (notice.show) {
    const text = notice.active
      ? t("billing.past_due", { date: fmtDay(notice.access_until) })
      : t("billing.stopped");
    const url = payUrl(notice);
    items.push({
      id: failureId(notice),
      header: t(notice.active ? "notice.title" : "notice.stopped_title"),
      text: notice.is_admin ? text : `${text} ${t("notice.ask_admin")}`,
      ...(url ? { link: url } : {}),
    });
  }
  if (notice.is_admin && notice.price_change) {
    const change = notice.price_change;
    items.push({ id: `price:${change.from}`, header: t("price.title"), text: priceText(change) });
  }
  if (notice.is_admin && notice.paid?.until) {
    items.push({
      id: `paid:${notice.paid.until}`,
      header: t("notice.paid_title"),
      text: t("notice.paid_text", { date: fmtDay(notice.paid.until).slice(0, 10) }),
    });
  }
  return items;
}

/** Puts each item in amoCRM's notification bell once per user (`APP.notifications.add_error`, the
 * call that keeps a notice in the bell). Without amoCRM's object (an older page) nothing happens. */
export function toBell(items: BellItem[], now: Date = new Date()): number {
  const notifications = typeof APP === "undefined" ? undefined : APP?.notifications;
  if (typeof notifications?.add_error !== "function") return 0;
  let added = 0;
  for (const item of items) {
    if (!firstTime(BELL_KEY, item.id)) continue;
    try {
      notifications.add_error({
        header: item.header,
        text: item.text,
        date: Math.floor(now.getTime() / 1000),
        ...(item.link ? { link: item.link } : {}),
      });
      added += 1;
    } catch {
      // amoCRM refused it: the window and the widget's own banners still tell
    }
  }
  return added;
}

/** On any amoCRM page: ask (on each page load, again after `ASK_EVERY_MS`) whether there is something
 * to tell, put it in the bell and show the window. Resolves true when a window was shown. */
export async function checkPaymentNotice(
  api: Api,
  doc: Document = document,
  now: () => number = Date.now,
  minGap: number = ASK_EVERY_MS,
): Promise<boolean> {
  if (lastAsked && now() - lastAsked < minGap) return false;
  let notice: Notice;
  try {
    notice = await api.notice();
  } catch (err) {
    // An answer (not connected, no rights) holds for a while; a network failure is asked
    // again on the next page.
    if (err instanceof ApiError && err.status > 0) lastAsked = now();
    return false;
  }
  lastAsked = now();
  toBell(bellItems(notice));
  if (doc.getElementById(LAYER_ID)) return false;
  // The failed payment first (once per user and failure); else a price rise this user has not
  // been told about yet.
  const change = notice.price_change;
  const seenKey = change ? PRICE_KEY + change.from : "";
  const payment = notice.show && firstTime(POPUP_KEY, failureId(notice));
  if (!payment && (!change || seenStore()?.getItem(seenKey))) return false;
  const layer = doc.createElement("div");
  layer.id = LAYER_ID;
  layer.className = "ld-notice-layer";
  const close = () => {
    render(null, layer);
    layer.remove();
  };
  layer.addEventListener("click", (event) => {
    if (event.target === layer) close();
  });
  doc.body.appendChild(layer);
  if (payment) render(<PaymentNotice notice={notice} onClose={close} />, layer);
  else if (change) {
    seenStore()?.setItem(seenKey, "1");
    render(<PriceNotice change={change} onClose={close} />, layer);
  }
  return true;
}

/** Once per page load: when the user comes back to the amoCRM tab, ask again (at most every
 * `FOCUS_GAP_MS`). */
export function watchNotice(api: Api, doc: Document = document): void {
  if (watching) return;
  watching = true;
  doc.addEventListener("visibilitychange", () => {
    if (doc.visibilityState === "visible") void checkPaymentNotice(api, doc, Date.now, FOCUS_GAP_MS).catch(() => undefined);
  });
}
