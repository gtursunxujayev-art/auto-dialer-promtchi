import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Api, Meta, Schedules } from "../src/lib/api";
import { setLang } from "../src/lib/i18n";
import { RuleEditor, defaultRule } from "../src/ui/RuleEditor";
import { ScheduleTab } from "../src/ui/ScheduleTab";

const META = {
  subdomain: "acme",
  is_admin: true,
  user_id: 11,
  users: [
    { id: 11, name: "Aziz", active: true, is_admin: true },
    { id: 12, name: "Bekzod", active: true, is_admin: false },
  ],
  pipelines: [{ id: 100, name: "Sotuv", statuses: [{ id: 1001, name: "Yangi", closed: false }] }],
  task_types: [{ id: 1, name: "Qöngiroq" }],
} as unknown as Meta;

beforeEach(() => setLang("uz"));
afterEach(cleanup);

describe("work schedule", () => {
  it("sets a weekly plan with a day off and saves the whole set", async () => {
    const saved: Schedules[] = [];
    const api = {
      schedules: vi.fn(async () => ({ timezone: "Asia/Tashkent", schedules: {} })),
      saveSchedules: vi.fn(async (body: Schedules) => {
        saved.push(body);
        return body;
      }),
    } as unknown as Api;
    const { container } = render(<ScheduleTab api={api} meta={META} />);
    await screen.findByText("Aziz");
    const card = container.querySelector("[data-user='11']")!;
    fireEvent.change(card.querySelector("[data-field=kind]")!, { target: { value: "week" } });
    const saturday = card.querySelector("[data-day='6'] input[type=checkbox]") as HTMLInputElement;
    expect(saturday.checked).toBe(false);
    fireEvent.input(card.querySelector("[data-field=new-day]")!, { target: { value: "2027-01-01" } });
    fireEvent.click(card.querySelector("[data-action=add-day]")!);
    fireEvent.click(screen.getByText("Saqlaş"));
    await waitFor(() => expect(saved).toHaveLength(1));
    const plan = saved[0].schedules["11"];
    expect(plan.kind).toBe("week");
    expect(plan.week!["1"]).toEqual([["09:00", "18:00"]]);
    expect(plan.week!["6"]).toEqual([]);
    expect(plan.days).toEqual({ "2027-01-01": [] });
    expect(saved[0].schedules["12"]).toBeUndefined(); // no schedule: works any time
    expect(await screen.findByText("Grafik saqlandi.")).toBeTruthy();
  });

  it("the rule editor sets shares, limits and hours", async () => {
    const onSave = vi.fn(async () => undefined);
    const body = { ...defaultRule(META), member_ids: [11, 12] };
    const { container } = render(<RuleEditor meta={META} initial={body} isNew onSave={onSave} onCancel={() => undefined} />);
    fireEvent.click(container.querySelector("input[name=mode][value=share]")!);
    fireEvent.input(container.querySelector("[data-share='11']")!, { target: { value: "70" } });
    fireEvent.input(container.querySelector("[data-share='12']")!, { target: { value: "30" } });
    fireEvent.input(container.querySelector("input[name=max_open_leads]")!, { target: { value: "25" } });
    fireEvent.click(container.querySelector("input[name=hours_enabled]")!);
    fireEvent.click(container.querySelector("input[name=use_schedule]")!);
    fireEvent.click(screen.getByText("Saqlaş"));
    await waitFor(() => expect(onSave).toHaveBeenCalled());
    const sent = (onSave.mock.calls[0] as unknown as [typeof body])[0];
    expect(sent.mode).toBe("share");
    expect(sent.shares).toEqual({ "11": 70, "12": 30 });
    expect(sent.max_open_leads).toBe(25);
    expect(sent.max_open_tasks).toBeNull();
    expect([sent.active_from, sent.active_to]).toEqual(["09:00", "18:00"]);
    expect(sent.use_schedule).toBe(true);
  });
});
