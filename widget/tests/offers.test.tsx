import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, type Api, type Offer, type Pulse } from "../src/lib/api";
import { setLang } from "../src/lib/i18n";
import { PulseRoot, startPulse } from "../src/ui/Offers";

const OFFER: Offer = {
  id: 7,
  lead_id: 42,
  lead_name: "Sardor, sayt",
  price: 1500000,
  rule_name: "Yangi lidlar",
  expires_at: "2026-12-20T10:01:00Z",
  seconds_left: 60,
};

function pulseApi(answers: Pulse[], extra: Partial<Record<keyof Api, unknown>> = {}) {
  let i = 0;
  return {
    pulse: vi.fn(async () => answers[Math.min(i++, answers.length - 1)]),
    setAway: vi.fn(async (away: boolean) => ({ away })),
    acceptOffer: vi.fn(async () => ({ ok: true, result: "accepted", lead_id: 42 })),
    declineOffer: vi.fn(async () => ({ ok: true, result: "declined" })),
    ...extra,
  } as unknown as Api;
}

const quiet: Pulse = { offers: [], away: false, switch: false, poll_seconds: 300 };

beforeEach(() => {
  setLang("uz");
  document.body.innerHTML = "";
});
afterEach(cleanup);

describe("accept window", () => {
  it("pops up a waiting lead with a timer and a sound, and accepts it", async () => {
    const sound = vi.fn();
    const api = pulseApi([{ offers: [OFFER], away: false, switch: true, poll_seconds: 10 }]);
    render(<PulseRoot api={api} sound={sound} />);
    const card = await screen.findByRole("alertdialog");
    expect(card.textContent).toContain("Sizga yangi lid");
    expect(card.textContent).toContain("Sardor, sayt");
    expect(card.textContent).toContain("1 500 000");
    expect(card.querySelector("[data-timer]")!.textContent).toBe("1:00");
    expect(sound).toHaveBeenCalledTimes(1);
    fireEvent.click(card.querySelector("[data-action=accept]")!);
    await waitFor(() => expect(card.querySelector("[data-outcome=accepted]")).toBeTruthy());
    expect(api.acceptOffer).toHaveBeenCalledWith(7);
    expect(card.querySelector("a")!.getAttribute("href")).toBe("/leads/detail/42");
  });

  it("says when another rep was first", async () => {
    const api = pulseApi([{ offers: [OFFER], away: false, switch: false, poll_seconds: 10 }], {
      acceptOffer: vi.fn(async () => {
        throw new ApiError(409, "taken");
      }),
    });
    render(<PulseRoot api={api} sound={() => undefined} />);
    fireEvent.click((await screen.findByRole("alertdialog")).querySelector("[data-action=accept]")!);
    expect(await screen.findByText("Bu lidni boşqa menejer oldi.")).toBeTruthy();
  });

  it("declining takes the card away", async () => {
    const api = pulseApi([{ offers: [OFFER], away: false, switch: false, poll_seconds: 10 }]);
    render(<PulseRoot api={api} sound={() => undefined} />);
    fireEvent.click((await screen.findByRole("alertdialog")).querySelector("[data-action=decline]")!);
    await waitFor(() => expect(screen.queryByRole("alertdialog")).toBeNull());
    expect(api.declineOffer).toHaveBeenCalledWith(7);
  });

  it("shows nothing when no rule needs it", async () => {
    const api = pulseApi([quiet]);
    const { container } = render(<PulseRoot api={api} sound={() => undefined} />);
    await waitFor(() => expect(api.pulse).toHaveBeenCalled());
    expect(container.textContent).toBe("");
  });

  it("the rep's own switch turns leads off and on", async () => {
    const api = pulseApi([{ offers: [], away: false, switch: true, poll_seconds: 10 }]);
    render(<PulseRoot api={api} sound={() => undefined} />);
    const button = await screen.findByText("Lid olaman");
    fireEvent.click(button);
    expect(await screen.findByText("Lid olmayapman")).toBeTruthy();
    expect(api.setAway).toHaveBeenCalledWith(true);
  });

  it("mounts once per page", () => {
    const api = pulseApi([quiet]);
    expect(startPulse(api)).toBe(true);
    expect(startPulse(api)).toBe(false);
    expect(document.querySelectorAll("#autodial-pulse")).toHaveLength(1);
  });
});
