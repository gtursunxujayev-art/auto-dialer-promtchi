import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Api, Meta, Report } from "../src/lib/api";
import { setLang } from "../src/lib/i18n";
import { ReportTab } from "../src/ui/ReportTab";
import { RuleEditor, defaultRule } from "../src/ui/RuleEditor";

const META = {
  subdomain: "acme",
  is_admin: true,
  user_id: 11,
  users: [
    { id: 11, name: "Aziz", active: true, is_admin: true },
    { id: 12, name: "Bekzod", active: true, is_admin: false },
  ],
  pipelines: [
    {
      id: 100,
      name: "Sotuv",
      statuses: [
        { id: 1001, name: "Yangi", closed: false },
        { id: 1002, name: "Işda", closed: false },
      ],
    },
  ],
  task_types: [{ id: 1, name: "Qöngiroq" }],
  lead_fields: [{ id: 501, name: "utm_source", type: "tracking_data", enums: [] }],
} as unknown as Meta;

const REPORT: Report = {
  days: 7,
  from: "2026-12-14",
  timezone: "Asia/Tashkent",
  totals: { assigned: 3, skipped: 1, failed: 0, waiting: 2 },
  reps: [
    { user_id: 12, assigned: 2, accepted: 2, client_owner: 1, offers: 3, missed: 1, declined: 0, avg_accept_seconds: 14, share: 0.667 },
    { user_id: 11, assigned: 1, accepted: 0, client_owner: 0, offers: 1, missed: 1, declined: 0, avg_accept_seconds: null, share: 0.333 },
  ],
  rules: [{ rule_id: 1, rule_name: "Yangi lidlar", assigned: 3, skipped: 1, failed: 0 }],
  per_day: [
    { date: "2026-12-19", assigned: 1 },
    { date: "2026-12-20", assigned: 2 },
  ],
};

beforeEach(() => setLang("uz"));
afterEach(cleanup);

describe("report and rule extras", () => {
  it("shows the head of sales' report and switches the period", async () => {
    const api = { report: vi.fn(async () => REPORT) } as unknown as Api;
    const { container } = render(<ReportTab api={api} meta={META} />);
    expect(await screen.findByText("Berildi: 3. Ötkazib yuborildi: 1. Xato: 0. Hozir kutmoqda: 2.")).toBeTruthy();
    const row = container.querySelector("[data-table=reps] [data-user='12']")!;
    expect(row.textContent).toBe("Bekzod267%1210" + "14 soniya");
    expect(container.querySelector("[data-table=days]")!.textContent).toContain("20.12.2026");
    fireEvent.click(container.querySelector("[data-period='30']")!);
    await waitFor(() => expect(api.report).toHaveBeenLastCalledWith(30));
  });

  it("sets conditions, the repeat-client option and the stage after giving", async () => {
    const onSave = vi.fn(async () => undefined);
    const body = { ...defaultRule(META), member_ids: [11] };
    const { container } = render(<RuleEditor meta={META} initial={body} isNew onSave={onSave} onCancel={() => undefined} />);
    fireEvent.click(container.querySelector("[data-action=add-condition]")!);
    const row = container.querySelector("[data-condition='0']")!;
    fireEvent.change(row.querySelector("[data-field=field]")!, { target: { value: "cf:501" } });
    fireEvent.change(row.querySelector("[data-field=op]")!, { target: { value: "contains" } });
    fireEvent.input(row.querySelector("[data-field=value]")!, { target: { value: "insta" } });
    fireEvent.click(container.querySelector("input[name=owner_first]")!);
    const move = container.querySelector("select[name=move_status]") as HTMLSelectElement;
    expect(Array.from(move.options).map((o) => o.value)).toEqual(["", "100:1002"]); // not the rule's own stage
    fireEvent.change(move, { target: { value: "100:1002" } });
    fireEvent.click(screen.getByText("Saqlaş"));
    await waitFor(() => expect(onSave).toHaveBeenCalled());
    const sent = (onSave.mock.calls[0] as unknown as [typeof body])[0];
    expect(sent.conditions).toEqual([{ field: "cf:501", op: "contains", value: "insta" }]);
    expect(sent.owner_first).toBe(true);
    expect([sent.move_pipeline_id, sent.move_status_id]).toEqual([100, 1002]);
  });
});
