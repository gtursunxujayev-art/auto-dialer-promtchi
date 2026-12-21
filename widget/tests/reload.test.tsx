import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Api } from "../src/lib/api";
import { setLang } from "../src/lib/i18n";
import { PrivateConnect, setReloadPage } from "../src/ui/PrivateConnect";

function fill(container: Element, name: string, value: string) {
  fireEvent.input(container.querySelector(`[name="${name}"]`)!, { target: { value } });
}

beforeEach(() => {
  setLang("en");
  sessionStorage.clear();
});
afterEach(cleanup);

describe("connect while amoCRM still holds an old pass", () => {
  it("reloads the page, and says why if the form comes back right after", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const reload = vi.fn();
    setReloadPage(reload);
    const onConnected = vi.fn();
    const api = { base: "https://x", connectPrivate: vi.fn(async () => ({ ok: true, subdomain: "acme", reload: true })) } as unknown as Api;
    const { container } = render(<PrivateConnect api={api} onConnected={onConnected} />);
    fill(container, "ld-int-id", "f31457f4-5b11-496e-8e95-3441dac7deef");
    fill(container, "ld-int-key", "k".repeat(64));
    fill(container, "ld-int-token", "token");
    fireEvent.click(container.querySelector('[data-action="connect"]')!);
    await screen.findByText(/Reloading the page/);
    vi.advanceTimersByTime(2000);
    expect(reload).toHaveBeenCalledOnce();
    expect(onConnected).not.toHaveBeenCalled();
    vi.useRealTimers();
    cleanup();
    // The page came back with the form: the old pass is still there.
    render(<PrivateConnect api={api} onConnected={onConnected} />);
    await waitFor(() => expect(screen.getByRole("alert").textContent).toContain("still gets a pass"));
  });
});
