import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, type Api, type Meta, type PrivateKeys } from "../src/lib/api";
import { setLang } from "../src/lib/i18n";
import { Dialer } from "../src/lib/dialer";
import { App } from "../src/ui/App";

const META: Meta = {
  subdomain: "acme",
  is_admin: true,
  user_id: 11,
  users: [{ id: 11, name: "Aziz", active: true, is_admin: true }],
  pipelines: [],
  billing: {
    enabled: true,
    active: true,
    status: "trial",
    paid_until: null,
    trial_until: "2026-12-21T12:00:00+00:00",
    discounts: [{ months: 12, percent: 50, ends_at: null }],
  },
  pay_url: {
    uz: "https://widget.promtchi.uz/subscribe/?widget=auto-dial&amo=acme",
    ru: "https://widget.promtchi.uz/ru/subscribe/?widget=auto-dial&amo=acme",
  },
  connection: "private",
  reconnect: false,
};

function fakeApi(meta: () => Promise<Meta>) {
  const sent: PrivateKeys[] = [];
  const api = {
    base: "https://lid.promtchi.uz",
    meta: vi.fn(meta),
    connectPrivate: vi.fn(async (keys: PrivateKeys) => {
      sent.push(keys);
      if (keys.client_secret === "wrong") throw new ApiError(400, "bad_keys");
      return { ok: true, subdomain: "acme" };
    }),
    rules: vi.fn(async () => []),
    log: vi.fn(async () => []),
    stats: vi.fn(async () => ({ today: {}, week: {} })),
  } as unknown as Api;
  return { api, sent };
}

function fill(container: Element, name: string, value: string) {
  const el = container.querySelector(`[name="${name}"]`) as HTMLInputElement;
  fireEvent.input(el, { target: { value } });
}

beforeEach(() => setLang("uz"));
afterEach(cleanup);

describe("private integration", () => {
  it("asks for the keys when the backend does not know the integration, then connects", async () => {
    let connected = false;
    const { api, sent } = fakeApi(async () => {
      if (!connected) throw new ApiError(401, "not_connected");
      return META;
    });
    const { container } = render(<App api={api} dialer={new Dialer(api)} />);
    await screen.findByText("Şaxsiy integratsiya orqali ulaş");
    expect(container.querySelector("[data-redirect]")!.textContent).toBe("https://lid.promtchi.uz/oauth/amocrm/callback");

    fill(container, "ld-int-id", "int-1");
    fill(container, "ld-int-key", "wrong");
    fill(container, "ld-int-token", "eyJ.token");
    fireEvent.click(container.querySelector('[data-action="connect"]')!);
    expect((await screen.findByRole("alert")).textContent).toContain("maxfiy kalit notöğri");

    fill(container, "ld-int-key", "secret-1");
    connected = true;
    fireEvent.click(container.querySelector('[data-action="connect"]')!);
    await waitFor(() => expect(container.querySelector("[data-connection=private]")).not.toBeNull());
    expect(sent[1]).toEqual({
      client_id: "int-1",
      client_secret: "secret-1",
      long_lived_token: "eyJ.token",
    });
    expect(container.querySelector("[data-private]")).toBeNull();
  });

  it("sends an authorization code instead of a token when asked", async () => {
    const { api, sent } = fakeApi(async () => {
      throw new ApiError(401, "not_connected");
    });
    const { container } = render(<App api={api} dialer={new Dialer(api)} />);
    await screen.findByText("Şaxsiy integratsiya orqali ulaş");
    fireEvent.click(container.querySelector('[data-action="toggle-code"]')!);
    fill(container, "ld-int-id", "int-1");
    fill(container, "ld-int-key", "secret-1");
    fill(container, "ld-int-token", "def502");
    fireEvent.click(container.querySelector('[data-action="connect"]')!);
    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0]).toEqual({
      client_id: "int-1",
      client_secret: "secret-1",
      auth_code: "def502",
    });
  });

  it("asks for new keys when the stored token stopped working", async () => {
    const { api } = fakeApi(async () => ({ ...META, reconnect: true, is_admin: false }));
    const { container } = render(<App api={api} dialer={new Dialer(api)} />);
    await screen.findByText(/saqlangan tokenni qabul qilmayapti/);
    expect(container.querySelector("[data-private]")).not.toBeNull();
  });

  it("shows the discount with a link that pays for exactly that plan", async () => {
    const { api } = fakeApi(async () => META);
    const { container } = render(<App api={api} dialer={new Dialer(api)} />);
    await waitFor(() => expect(container.querySelector("[data-discounts]")).not.toBeNull());
    expect(container.querySelector("[data-discounts]")!.textContent).toContain("12 oylik tarifga 50% çegirma");
    const link = screen.getByText("12 oyga tölaş");
    expect(link.getAttribute("href")).toBe(`${META.pay_url.uz}&months=12`);
  });
  it("gives the browser no login form to fill: no password box, autofill off", async () => {
    const { api } = fakeApi(async () => {
      throw new ApiError(401, "not_connected");
    });
    const { container } = render(<App api={api} dialer={new Dialer(api)} />);
    await waitFor(() => expect(container.querySelector("[data-private]")).not.toBeNull());
    expect(container.querySelector('input[type="password"]')).toBeNull();
    for (const name of ["ld-int-id", "ld-int-key", "ld-int-token"]) {
      const el = container.querySelector(`[name="${name}"]`)!;
      expect(el.getAttribute("autocomplete")).toBe("off");
    }
    expect(container.querySelector('[name="ld-int-key"]')!.classList.contains("ld-masked")).toBe(true);
  });
});

describe("private connect error text", () => {
  it("names the reason instead of a general error", async () => {
    const { errorText } = await import("../src/ui/PrivateConnect");
    setLang("en");
    expect(errorText(new ApiError(400, "bad_secret"))).toMatch(/secret key does not match/);
    expect(errorText(new ApiError(400, "other_integration"))).toMatch(/another integration/);
    expect(errorText(new ApiError(400, "new_reason", "Words from the server."))).toBe("Words from the server.");
    expect(errorText(new ApiError(0, "network"))).toMatch(/reach our server/);
    expect(errorText(new ApiError(422, "http_422"))).toMatch(/fields is filled in wrong/);
    expect(errorText(new ApiError(429, "http_429"))).toMatch(/Too many tries/);
    expect(errorText(new ApiError(502, "http_502"))).toMatch(/server had a problem/);
    expect(errorText(new Error("x"))).toMatch(/Something went wrong/);
  });
});
