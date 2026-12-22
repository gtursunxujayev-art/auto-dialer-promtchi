/** Starting a call through the phone system the client already has in amoCRM / Kommo.
 *
 * Phone-system widgets (Sipuni, UTeL, Zadarma, OnlinePBX ...) add a "call" action to phone
 * numbers in the lead card (`self.add_action("phone", ...)`): clicking a number opens a small
 * list of actions, and the phone system's item there starts the call. We open the lead card and
 * do the same clicks. Ways tried in order:
 *   1. "tips": click the number, then the call item of the list that opens;
 *   2. "tel": a `tel:` / `sip:` / `callto:` link on the number (softphones such as MicroSIP);
 *   3. none found: the manager clicks the number in the card by hand ("manual").
 * The result is read on the server from the call record the phone system writes either way.
 */

export type How = "tips" | "tel" | "manual" | "no_line";

/** UTeL presses nothing for a user who has no UTeL line (SIP user) attached: its "phone" action
 * returns without a call or a message (read from UTeL's widget on najotnur01, 2026-12-22, where
 * the Admin user had none). UTeL keeps that user's line in this page global. */
export function utelHasNoLine(win: unknown = globalThis): boolean {
  const info = (win as { __AMO_UTEL_WIDGET_INFO__?: { sip_user?: { attached?: unknown } | null } })
    .__AMO_UTEL_WIDGET_INFO__;
  return !!info && !info.sip_user?.attached;
}

/** The last 9 digits: "+998 (90) 123-45-67" and "901234567" are the same number. */
export function tail9(phone: string): string {
  return phone.replace(/\D/g, "").slice(-9);
}

function sameNumber(text: string, phone: string): boolean {
  const want = tail9(phone);
  return want.length >= 7 && tail9(text) === want;
}

const NUMBER_SELECTORS = [
  ".control-phone__formatted",
  ".js-linked-with-actions",
  "[data-type='phone']",
  ".linked-form__field__value",
  "a[href^='tel:']",
  "a[href^='sip:']",
  "a[href^='callto:']",
];

const TIP_SELECTORS = [".tips-item", ".js-tips-item", ".tips__item", "[class*='tips'] li", "[class*='tips'] a"];
const CALL_WORDS = /позвонить|звонок|call|qöngiroq|qo'ng'iroq|набрать/i;

function visible(el: Element): boolean {
  const box = (el as HTMLElement).getBoundingClientRect?.();
  return !box || box.width > 0 || box.height > 0 || (el as HTMLElement).offsetParent !== null;
}

/** The element in the open card that shows this number (the innermost match). */
export function findNumber(doc: Document, phone: string): HTMLElement | null {
  for (const selector of NUMBER_SELECTORS) {
    for (const el of Array.from(doc.querySelectorAll<HTMLElement>(selector))) {
      const text = el.getAttribute("href") ?? (el as HTMLInputElement).value ?? el.textContent ?? "";
      if (sameNumber(text, phone) || sameNumber(el.textContent ?? "", phone)) return el;
    }
  }
  return null;
}

/** The phone system's "call" item in the list that opened after clicking the number.
 *
 * amoCRM marks every phone system's item with `data-type="phone"` and the phone system's code in
 * `data-widget`. With one phone system the item says "Позвонить" / "Call"; with several (UTeL and
 * onlinePBX on najotnur01) each item shows only the phone system's NAME ("UTel", "onlinePBX"), so
 * the item is found by its mark, not by a word. Copy, edit, Telegram, SMS items are never pressed. */
export function findCallItem(doc: Document, prefer = ""): HTMLElement | null {
  const items: HTMLElement[] = [];
  for (const selector of TIP_SELECTORS) {
    for (const el of Array.from(doc.querySelectorAll<HTMLElement>(selector))) {
      if (!items.includes(el) && visible(el)) items.push(el);
    }
  }
  const label = (el: HTMLElement) =>
    `${el.textContent ?? ""} ${el.getAttribute("title") ?? ""} ${el.getAttribute("data-widget") ?? ""}`;
  const marked = items.filter((el) => el.getAttribute("data-type") === "phone");
  const worded = items.filter(
    (el) => !el.hasAttribute("data-type") && CALL_WORDS.test(`${label(el)} ${el.className}`),
  );
  const calls = marked.length ? marked : worded;
  // Several phone systems on one number (UTeL and onlinePBX ...): the one the admin named.
  const want = squash(prefer);
  const named = want ? calls.find((el) => squash(label(el)).includes(want)) : undefined;
  return named ?? calls[0] ?? null;
}

/** "UTeL", "U-Tel" and "utel" are the same name. */
function squash(text: string): string {
  return text.toLowerCase().replace(/[^a-z0-9а-яё]/g, "");
}

function click(el: HTMLElement): void {
  for (const type of ["mousedown", "mouseup", "click"]) {
    el.dispatchEvent(new MouseEvent(type, { bubbles: true, cancelable: true, view: el.ownerDocument.defaultView }));
  }
}

const sleep = (ms: number) => new Promise((done) => setTimeout(done, ms));

/** Waits for `find` to return something, up to `ms`. */
export async function waitFor<T>(find: () => T | null, ms: number, step = 150): Promise<T | null> {
  const until = Date.now() + ms;
  for (;;) {
    const found = find();
    if (found) return found;
    if (Date.now() >= until) return null;
    await sleep(step);
  }
}

/** Presses the phone system's call button for `phone` in the open lead card.
 *
 * amoCRM draws the number before it wires up the number's click (seen live on najotnur01,
 * 2026-12-22: a click 1.2 s after opening the card did nothing, the same click a moment later
 * opened the list). So the number is clicked again, up to `tries` times, until the call item
 * shows; a list that opened without it (the phone system not loaded yet) is closed first. */
export async function pressCall(
  doc: Document,
  phone: string,
  waitMs = 8000,
  prefer = "",
  tries = 5,
): Promise<How> {
  let number = await waitFor(() => findNumber(doc, phone), waitMs);
  if (!number) return "manual";
  const menuMs = Math.min(1500, waitMs);
  const isTel = (el: HTMLElement) => /^(tel|sip|callto):/i.test((el.closest("a") ?? el).getAttribute("href") ?? "");
  // A tel: link dials on every click: it is clicked once only.
  const rounds = isTel(number) ? 1 : tries;
  for (let attempt = 0; attempt < rounds; attempt++) {
    if (attempt > 0) {
      closeTips(doc);
      number = findNumber(doc, phone) ?? number; // the card may have been drawn again
    }
    click(number);
    const item = await waitFor(() => findCallItem(doc, prefer), menuMs);
    if (item) {
      if (item.getAttribute("data-widget") === "utel" && utelHasNoLine(doc.defaultView ?? globalThis)) {
        return "no_line"; // pressing it would do nothing: the manager is told why
      }
      click(item);
      return "tips";
    }
  }
  if (isTel(number)) {
    ((number.closest("a") ?? number) as HTMLElement).click();
    return "tel";
  }
  return "manual";
}

/** Closes an open list of number actions (amoCRM closes it on a click outside). */
function closeTips(doc: Document): void {
  const open = TIP_SELECTORS.some((selector) =>
    Array.from(doc.querySelectorAll<HTMLElement>(selector)).some((el) => visible(el)),
  );
  if (open && doc.body) click(doc.body);
}

// amoCRM's page global (support asks widgets to read APP, not AMOCRM).
declare const APP: { router?: { navigate?: (url: string, opts: { trigger: boolean }) => void } } | undefined;

/** Opens the lead card without reloading amoCRM when its router is there; else loads the page
 * (the calling panel picks up again after the reload). */
export function openLead(leadId: number, win: Window = window): "router" | "reload" {
  const url = `/leads/detail/${leadId}`;
  try {
    const router = typeof APP === "undefined" ? undefined : APP?.router;
    if (router?.navigate) {
      router.navigate(url, { trigger: true });
      return "router";
    }
  } catch {
    // fall through to a page load
  }
  win.location.assign(url);
  return "reload";
}

/** The lead card of `leadId` is the page shown now. */
export function onLeadCard(leadId: number, win: Window = window): boolean {
  return new RegExp(`/leads/detail/${leadId}(?:[/?#]|$)`).test(win.location.pathname + win.location.search);
}
