import { cleanup, render, screen, waitFor } from "@testing-library/preact";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, type Api } from "../src/lib/api";
import { setLang } from "../src/lib/i18n";
import { SettingsModal, pageUrl } from "../src/ui/SettingsModal";

function api(meta: () => Promise<unknown>): Api {
  return { base: "https://dial.example.com", meta: vi.fn(meta), connectPrivate: vi.fn() } as unknown as Api;
}

beforeEach(() => setLang("ru"));
afterEach(cleanup);

describe("widget window in amoCRM settings", () => {
  it("shows the keys form while the private integration is not connected", async () => {
    const { container } = render(<SettingsModal api={api(async () => Promise.reject(new ApiError(401, "not_connected")))} code="w1" />);
    await waitFor(() => expect(container.querySelector("[data-private]")).not.toBeNull());
    expect(container.querySelector('[name="ld-int-id"]')).not.toBeNull();
  });

  it("links to the widget page once connected", async () => {
    render(<SettingsModal api={api(async () => ({}))} code="promtchi_dial" />);
    const link = await screen.findByText("Открыть страницу виджета");
    expect(link.getAttribute("href")).toBe("/settings/widgets/promtchi_dial/");
    expect(pageUrl("a b")).toBe("/settings/widgets/a%20b/");
  });

  it("adds nothing for any other answer", async () => {
    const { container } = render(<SettingsModal api={api(async () => Promise.reject(new ApiError(401, "not_installed")))} code="w1" />);
    await new Promise((r) => setTimeout(r, 20));
    expect(container.innerHTML).toBe("");
  });
});
