import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Api, Meta } from "../src/lib/api";
import { Dialer } from "../src/lib/dialer";
import { DialerPanel } from "../src/ui/DialerPanel";
import { forgetLauncher, pipelineNow } from "../src/ui/Launcher";

const META = {
  subdomain: "demo",
  is_admin: false,
  user_id: 7,
  users: [],
  pipelines: [
    { id: 100, name: "Sotuv", statuses: [{ id: 1001, name: "Yangi lid", color: null, closed: false }, { id: 142, name: "Won", color: null, closed: true }] },
    { id: 200, name: "Intensiv", statuses: [{ id: 2001, name: "Termiz", color: null, closed: false }, { id: 2002, name: "Buxoro", color: null, closed: false }] },
  ],
  billing: {},
  pay_url: { uz: "", ru: "" },
} as unknown as Meta;

function fakeApi(canDial = true) {
  return {
    settings: vi.fn(async () => ({
      settings: { scope: "own", call_days: [1, 2, 3, 4, 5, 6, 7], call_from: "09:00", call_to: "18:00", ring_seconds: 30 },
      can_dial: canDial,
    })),
    meta: vi.fn(async () => META),
    current: vi.fn(async () => ({ session: null, call: null })),
    start: vi.fn(async () => ({ session: { id: 5, paused: false } })),
    next: vi.fn(async () => ({ wait: "empty" })),
    ping: vi.fn(async () => ({ session: { id: 5, paused: false } })),
    stop: vi.fn(async () => ({ ok: true })),
  };
}

const env = {
  now: () => 0,
  setTimeout: (() => 0) as unknown as typeof setTimeout,
  clearTimeout: () => undefined,
  win: window,
  doc: document,
};

afterEach(() => {
  cleanup();
  forgetLauncher();
  localStorage.clear();
  history.pushState({}, "", "/");
});

describe("floating Auto-dial button", () => {
  it("starts from the pipeline the manager is looking at", () => {
    expect(pipelineNow(META, "/leads/pipeline/200/", null)).toBe(200);
    expect(pipelineNow(META, "/leads/detail/5", "200")).toBe(200);
    expect(pipelineNow(META, "/todo/", null)).toBe(100);
    expect(pipelineNow(META, "/leads/pipeline/999/", "nope")).toBe(100);
  });

  it("shows a round button with no run, opens the stages of the current pipeline and starts", async () => {
    history.pushState({}, "", "/leads/pipeline/200/");
    const api = fakeApi();
    const dialer = new Dialer(api as unknown as Api, env as never);
    render(<DialerPanel dialer={dialer} api={api as unknown as Api} />);
    fireEvent.click(document.querySelector("[data-action=open-launcher]")!);
    await screen.findByText("Termiz");
    expect(screen.queryByText("Yangi lid")).toBeNull(); // another pipeline's stage
    fireEvent.click(document.querySelector("[data-action=start]")!);
    await screen.findByText(/Kamida bitta bosqiçni tanlang/);
    fireEvent.click(screen.getByText("Termiz"));
    fireEvent.click(document.querySelector("[data-action=start]")!);
    await waitFor(() => expect(api.start).toHaveBeenCalledWith([[200, 2001]], "own"));
  });

  it("tells a manager the admin did not turn Auto-dial on for", async () => {
    const api = fakeApi(false);
    render(<DialerPanel dialer={new Dialer(api as unknown as Api, env as never)} api={api as unknown as Api} />);
    fireEvent.click(document.querySelector("[data-action=open-launcher]")!);
    await screen.findByText(/Administrator sizga avto qöngiroqni yoqmagan/);
  });
});
