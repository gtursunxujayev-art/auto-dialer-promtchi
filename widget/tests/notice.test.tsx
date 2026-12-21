import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, type Api, type Meta, type Notice } from "../src/lib/api";
import { setLang } from "../src/lib/i18n";
import { BillingBanner, PriceBanner } from "../src/ui/App";
import { ASK_EVERY_MS, checkPaymentNotice, FOCUS_GAP_MS, resetNoticeClock, watchNotice } from "../src/ui/Notice";

const PAY = { uz: "https://widget.promtchi.uz/subscribe/?amo_account_id=555", ru: "https://widget.promtchi.uz/ru/subscribe/" };

function noticeApi(answer: Notice | Error) {
  return {
    notice: vi.fn(async () => {
      if (answer instanceof Error) throw answer;
      return answer;
    }),
  } as unknown as Api;
}

beforeEach(() => {
  setLang("uz");
  resetNoticeClock();
  for (const key of Object.keys(localStorage)) if (key.startsWith("promtchi-autodial-")) localStorage.removeItem(key);
  document.body.innerHTML = "";
});
afterEach(cleanup);

describe("payment notice", () => {
  it("tells every user once per session while the widget still works", async () => {
    const api = noticeApi({ show: true, active: true, access_until: "2026-12-17T10:00:00Z", is_admin: false, pay_url: PAY });
    expect(await checkPaymentNotice(api)).toBe(true);
    const layer = document.getElementById("autodial-notice")!;
    expect(layer.textContent).toContain("obuna tölovi ötmadi");
    expect(layer.textContent).toContain("17.12.2026");
    expect(layer.textContent).toContain("administratori"); // not an admin
    expect(layer.querySelector("a")!.getAttribute("href")).toBe(PAY.uz);
    fireEvent.click(layer.querySelector("[data-action=notice-later]")!);
    expect(document.getElementById("autodial-notice")).toBeNull();
    // Next amoCRM page of the same page load: not asked again.
    expect(await checkPaymentNotice(api)).toBe(false);
    expect(api.notice).toHaveBeenCalledTimes(1);
    // A reload asks again, but this failure's window is shown to a user once.
    resetNoticeClock();
    expect(await checkPaymentNotice(api)).toBe(false);
    expect(api.notice).toHaveBeenCalledTimes(2);
    // Once the widget has stopped: one more window.
    resetNoticeClock();
    expect(await checkPaymentNotice(noticeApi({ show: true, active: false, is_admin: false, pay_url: PAY }))).toBe(true);
  });

  it("asks again when the user comes back to the tab", async () => {
    const api = noticeApi({ show: false });
    await checkPaymentNotice(api);
    watchNotice(api);
    watchNotice(api); // once per page load
    const now = Date.now();
    vi.spyOn(Date, "now").mockReturnValue(now + FOCUS_GAP_MS + 1);
    try {
      document.dispatchEvent(new Event("visibilitychange"));
      await new Promise((r) => setTimeout(r, 0));
      expect(api.notice).toHaveBeenCalledTimes(2);
    } finally {
      vi.restoreAllMocks();
    }
  });

  it("asks again in an open tab after a while", async () => {
    const api = noticeApi({ show: false });
    let clock = 1_000_000;
    await checkPaymentNotice(api, document, () => clock);
    clock += ASK_EVERY_MS - 1;
    await checkPaymentNotice(api, document, () => clock);
    expect(api.notice).toHaveBeenCalledTimes(1);
    clock += 2;
    await checkPaymentNotice(api, document, () => clock);
    expect(api.notice).toHaveBeenCalledTimes(2);
  });

  it("puts each notice in amoCRM's bell once per user", async () => {
    const add = vi.fn();
    (globalThis as { APP?: unknown }).APP = { notifications: { add_error: add }, constant: () => ({ id: 77 }) };
    try {
      const failed = { show: true, active: true, access_until: "2026-12-17T10:00:00Z", paid_until: "2026-12-14T10:00:00Z", is_admin: false, pay_url: PAY };
      await checkPaymentNotice(noticeApi(failed));
      expect(add).toHaveBeenCalledTimes(1);
      const first = add.mock.calls[0]![0];
      expect(first.header).toBe("Avto qöngiroq: obuna tölovi ötmadi");
      expect(first.text).toContain("administratori");
      expect(first.link).toBe(PAY.uz);
      expect(typeof first.date).toBe("number");
      resetNoticeClock();
      await checkPaymentNotice(noticeApi(failed));
      expect(add).toHaveBeenCalledTimes(1); // already in this user's bell
      resetNoticeClock();
      await checkPaymentNotice(noticeApi({ show: false, is_admin: false, paid: { until: "2027-01-18T10:00:00Z" } }));
      expect(add).toHaveBeenCalledTimes(1); // a manager is not told about payments
      resetNoticeClock();
      await checkPaymentNotice(noticeApi({ show: false, is_admin: true, paid: { until: "2027-01-18T10:00:00Z" } }));
      expect(add).toHaveBeenCalledTimes(2);
      expect(add.mock.calls[1]![0].header).toBe("Avto qöngiroq: obuna yangilandi");
      expect(add.mock.calls[1]![0].text).toContain("18.01.2027");
    } finally {
      delete (globalThis as { APP?: unknown }).APP;
    }
  });

  it("says the widget stopped after the grace days", async () => {
    setLang("ru");
    await checkPaymentNotice(noticeApi({ show: true, active: false, is_admin: true, pay_url: PAY }));
    const text = document.getElementById("autodial-notice")!.textContent!;
    expect(text).toContain("виджет остановлен");
    expect(text).not.toContain("администратор аккаунта");
  });

  it("shows nothing when paid, and retries only after a network failure", async () => {
    expect(await checkPaymentNotice(noticeApi({ show: false }))).toBe(false);
    expect(document.getElementById("autodial-notice")).toBeNull();
    resetNoticeClock();
    const failing = noticeApi(new ApiError(0, "network"));
    await checkPaymentNotice(failing);
    await checkPaymentNotice(failing);
    expect(failing.notice).toHaveBeenCalledTimes(2); // asked again on the next page
    const refused = noticeApi(new ApiError(401, "not_connected"));
    await checkPaymentNotice(refused);
    await checkPaymentNotice(refused);
    expect(refused.notice).toHaveBeenCalledTimes(1); // an answer holds for a while
  });
});

const META = {
  subdomain: "acme",
  is_admin: true,
  user_id: 11,
  users: [],
  pipelines: [],
  task_types: [],
  pay_url: PAY,
  webhook_error: null,
} as unknown as Meta;

describe("billing banner", () => {
  it("warns in the grace days and after them", () => {
    const api = {} as Api;
    const grace = { ...META, billing: { enabled: true, active: true, status: "past_due", paid_until: "2026-12-14T10:00:00Z", trial_until: null, access_until: "2026-12-17T10:00:00Z", payment_failed: true } };
    const { unmount } = render(<BillingBanner meta={grace} api={api} onChanged={() => undefined} />);
    expect(screen.getByRole("alert").textContent).toContain("17.12.2026");
    unmount();
    const stopped = { ...META, billing: { ...grace.billing, active: false, status: "suspended", access_until: null } };
    render(<BillingBanner meta={stopped} api={api} onChanged={() => undefined} />);
    expect(screen.getByRole("alert").textContent).toContain("vidjet töxtadi");
  });

  it("lets an admin turn off the auto-payment after a confirm", async () => {
    const onChanged = vi.fn();
    const api = { cancelBilling: vi.fn(async () => ({ billing: {} })) } as unknown as Api;
    const paid = { ...META, billing: { enabled: true, active: true, status: "active", paid_until: "2027-01-14T10:00:00Z", trial_until: null } };
    render(<BillingBanner meta={paid} api={api} onChanged={onChanged} />);
    fireEvent.click(screen.getByText("Avtotölovni öçiriş"));
    expect(screen.getByText(/Avtotölov öçirilsinmi/).textContent).toContain("14.01.2027");
    fireEvent.click(screen.getByText("Ha"));
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(api.cancelBilling).toHaveBeenCalledTimes(1);
  });

  it("offers no cancel to a non-admin", () => {
    const paid = { ...META, is_admin: false, billing: { enabled: true, active: true, status: "active", paid_until: "2027-01-14T10:00:00Z", trial_until: null } };
    const { container } = render(<BillingBanner meta={paid} api={{} as Api} onChanged={() => undefined} />);
    expect(container.textContent).toBe("");
  });
});

describe("price change notice", () => {
  const change = { period_months: 1, old_amount_uzs: 99000, new_amount_uzs: 119000, from: "2027-01-20T10:00:00Z" };

  beforeEach(() => localStorage.clear());

  it("tells each user once per browser, and a payment failure goes first", async () => {
    expect(await checkPaymentNotice(noticeApi({ show: false, price_change: change }))).toBe(true);
    const text = document.getElementById("autodial-notice")!.textContent!;
    expect(text).toContain("narx özgaradi");
    expect(text).toContain("20.01.2027");
    expect(text).toContain("99 000");
    expect(text).toContain("119 000");
    fireEvent.click(document.querySelector("[data-action=price-ok]")!);
    resetNoticeClock(); // a new session: already told, not shown again
    expect(await checkPaymentNotice(noticeApi({ show: false, price_change: change }))).toBe(false);

    resetNoticeClock();
    localStorage.clear();
    await checkPaymentNotice(noticeApi({ show: true, active: true, is_admin: true, pay_url: PAY, price_change: change }));
    expect(document.getElementById("autodial-notice")!.textContent).toContain("obuna tölovi ötmadi");
  });

  it("is on the widget page as a banner", () => {
    setLang("en");
    const meta = { ...META, billing: { enabled: true, active: true, status: "active", paid_until: null, trial_until: null, price_change: change } };
    const { container } = render(<PriceBanner meta={meta} />);
    expect(container.textContent).toContain("From 20.01.2027, the 1-month subscription will cost 119 000 UZS instead of 99 000 UZS.");
  });
});

describe("cancel in the grace days", () => {
  it("is offered to admins and says the widget stops at once", () => {
    const api = { cancelBilling: vi.fn(async () => ({ billing: {} })) } as unknown as Api;
    const grace = { ...META, billing: { enabled: true, active: true, status: "past_due", paid_until: "2026-01-01T00:00:00Z", trial_until: null, access_until: "2026-01-04T00:00:00Z", payment_failed: true } };
    render(<BillingBanner meta={grace} api={api} onChanged={() => undefined} />);
    fireEvent.click(screen.getByText("Avtotölovni öçiriş"));
    expect(screen.getByText(/darhol töxtaydi/)).toBeTruthy();
  });
});
