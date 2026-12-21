import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Api, DialSettings, Meta, Stage, Stats } from "../src/lib/api";
import { Dialer } from "../src/lib/dialer";
import { setLang } from "../src/lib/i18n";
import { App } from "../src/ui/App";

const META: Meta = {
  subdomain: "acme",
  is_admin: true,
  user_id: 11,
  users: [
    { id: 11, name: "Aziz", active: true, is_admin: true },
    { id: 12, name: "Bekzod", active: true, is_admin: false },
    { id: 14, name: "Old", active: false, is_admin: false },
  ],
  pipelines: [
    {
      id: 100,
      name: "Sotuv",
      statuses: [
        { id: 1001, name: "Yangi", closed: false },
        { id: 1002, name: "Işda", closed: false },
        { id: 142, name: "Won", closed: true },
      ],
    },
  ],
  billing: { enabled: true, active: true, status: "trial", paid_until: null, trial_until: "2026-12-28T12:00:00+00:00" },
  pay_url: { uz: "https://widget.promtchi.uz/widgets/auto-dial/", ru: "https://widget.promtchi.uz/ru/widgets/auto-dial/" },
};

const SETTINGS: DialSettings = {
  timezone: "Asia/Tashkent",
  call_days: [1, 2, 3, 4, 5, 6, 7],
  call_from: "09:00",
  call_to: "18:00",
  max_attempts: 3,
  retry_minutes: 60,
  no_answer_pipeline_id: null,
  no_answer_status_id: null,
  no_answer_note: true,
  answered_pipeline_id: null,
  answered_status_id: null,
  scope: "own",
  take_over: true,
  user_ids: [],
  order: "new",
  ring_seconds: 45,
  phone_system: "",
};

const STATS: Stats = {
  users: [
    { user_id: 11, runs: 2, minutes: 40, calls: 12, answered: 5, not_answered: 7, talk_s: 600, given_up: 2, no_phone: 1, last_run_at: null },
    { user_id: 12, runs: 1, minutes: 15, calls: 6, answered: 1, not_answered: 5, talk_s: 60, given_up: 0, no_phone: 0, last_run_at: null },
  ],
  total: { runs: 3, minutes: 55, calls: 18, answered: 6, not_answered: 12, talk_s: 660, given_up: 2 },
  since: "2026-12-14T00:00:00+00:00",
  days: 7,
  all: true,
};

function fakeApi(meta: Meta = META, can_dial = true) {
  const saved: DialSettings[] = [];
  const started: { stages: Stage[]; scope: string }[] = [];
  const api = {
    meta: vi.fn(async () => meta),
    settings: vi.fn(async () => ({ settings: { ...SETTINGS }, can_dial })),
    saveSettings: vi.fn(async (body: DialSettings) => {
      saved.push(body);
      return { settings: body };
    }),
    current: vi.fn(async () => ({ session: null, call: null })),
    start: vi.fn(async (stages: Stage[], scope: "own" | "all") => {
      started.push({ stages, scope });
      return { session: { id: 5, user_id: 11, stages, scope, paused: false, started_at: "", ended_at: null } };
    }),
    next: vi.fn(async () => ({ wait: "empty" })),
    ping: vi.fn(),
    stop: vi.fn(async () => ({ ok: true })),
    stats: vi.fn(async () => STATS),
    calls: vi.fn(async () => []),
  } as unknown as Api;
  return { api, saved, started };
}

beforeEach(() => {
  setLang("uz");
  localStorage.clear();
  sessionStorage.clear();
});
afterEach(cleanup);

describe("App", () => {
  it("shows the trial banner with the payment link", async () => {
    const { api } = fakeApi();
    render(<App api={api} dialer={new Dialer(api)} />);
    const link = await screen.findByText("Obunani rasmiylaştiriş");
    expect(link.getAttribute("href")).toBe(META.pay_url.uz);
  });

  it("starts calling the picked open stages", async () => {
    const { api, started } = fakeApi();
    const dialer = new Dialer(api);
    const { container } = render(<App api={api} dialer={dialer} />);
    await screen.findByText("Qöngiroqlarni boşlaş");
    // Closed stages are not offered.
    expect(container.querySelector('[data-stage="100:142"]')).toBeNull();
    fireEvent.click(container.querySelector('[data-action="start"]')!);
    expect(await screen.findByText("Kamida bitta bosqiçni tanlang.")).toBeTruthy();
    fireEvent.click(container.querySelector('[data-stage="100:1002"] input')!);
    fireEvent.click(container.querySelector('[data-action="start"]')!);
    await waitFor(() => expect(started).toEqual([{ stages: [[100, 1002]], scope: "own" }]));
    expect(await screen.findByText(/Qöngiroqlar ketmoqda/)).toBeTruthy();
    // The picked stages are remembered for next time.
    expect(JSON.parse(localStorage.getItem("promtchi-autodial-stages")!)).toEqual([[100, 1002]]);
    dialer.stop();
  });

  it("tells a user the admin did not let them call", async () => {
    const { api } = fakeApi({ ...META, is_admin: false, user_id: 12 }, false);
    render(<App api={api} dialer={new Dialer(api)} />);
    expect(await screen.findByText("Administrator sizga avto qöngiroqni yoqmagan.")).toBeTruthy();
  });

  it("shows everyone's numbers to the admin", async () => {
    const { api } = fakeApi();
    const { container } = render(<App api={api} dialer={new Dialer(api)} />);
    fireEvent.click(await screen.findByText("Statistika"));
    expect(await screen.findByText("Bekzod")).toBeTruthy();
    expect(container.querySelector("[data-total]")?.textContent).toContain("18");
    expect(api.stats).toHaveBeenCalledWith(1, undefined);
  });

  it("lets the admin save the calling rules", async () => {
    const { api, saved } = fakeApi();
    const { container } = render(<App api={api} dialer={new Dialer(api)} />);
    fireEvent.click(await screen.findByText("Sozlamalar"));
    const attempts = await waitFor(() => {
      const el = container.querySelector('[data-field="max_attempts"]');
      expect(el).not.toBeNull();
      return el as HTMLInputElement;
    });
    fireEvent.input(attempts, { target: { value: "5" } });
    fireEvent.click(container.querySelector('[data-day="7"] input')!);
    fireEvent.click(container.querySelector('[data-action="save"]')!);
    await waitFor(() => expect(saved).toHaveLength(1));
    expect(saved[0]).toMatchObject({ max_attempts: 5, call_days: [1, 2, 3, 4, 5, 6] });
    expect(await screen.findByText("Saqlandi")).toBeTruthy();
  });

  it("switches to Russian", async () => {
    const { api } = fakeApi();
    render(<App api={api} dialer={new Dialer(api)} />);
    await screen.findByText("Avto qöngiroq");
    fireEvent.click(screen.getByText("RU"));
    expect(await screen.findByText("Автообзвон")).toBeTruthy();
  });
});
