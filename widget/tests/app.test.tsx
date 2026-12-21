import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/preact";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Api, Meta, Rule, RuleBody } from "../src/lib/api";
import { setLang } from "../src/lib/i18n";
import { App } from "../src/ui/App";
import { validate } from "../src/ui/RuleEditor";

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
  task_types: [{ id: 1, name: "Qöngiroq" }],
  billing: { enabled: true, active: false, status: "expired", paid_until: null, trial_until: null },
  pay_url: { uz: "https://widget.promtchi.uz/widgets/lead-distribution/", ru: "https://widget.promtchi.uz/ru/widgets/lead-distribution/" },
  webhook_error: null,
};

function fakeApi(rules: Rule[] = []) {
  const created: RuleBody[] = [];
  const api = {
    meta: vi.fn(async () => META),
    rules: vi.fn(async () => rules),
    createRule: vi.fn(async (body: RuleBody) => {
      created.push(body);
      const rule = { ...body, id: 1, position: 1, last_user_id: null, next_user_id: body.member_ids[0] };
      rules.push(rule);
      return rule;
    }),
    updateRule: vi.fn(),
    deleteRule: vi.fn(),
    reorder: vi.fn(),
    log: vi.fn(async () => []),
    stats: vi.fn(async () => ({ today: {}, week: {} })),
  } as unknown as Api;
  return { api, created };
}

beforeEach(() => setLang("uz"));
afterEach(cleanup);

describe("App", () => {
  it("shows the unpaid banner with the payment link", async () => {
    const { api } = fakeApi();
    render(<App api={api} />);
    const link = await screen.findByText("Obunani rasmiylaştiriş");
    expect(link.getAttribute("href")).toBe(META.pay_url.uz);
    expect(screen.getByRole("alert").textContent).toContain("Obuna faol emas");
  });

  it("says when the trial lead cap is used up", async () => {
    const { api } = fakeApi();
    const billing = { ...META.billing, status: "trial_limit", trial_used: 100, trial_limit: 100 };
    (api.meta as ReturnType<typeof vi.fn>).mockResolvedValue({ ...META, billing });
    render(<App api={api} />);
    expect((await screen.findByRole("alert")).textContent).toContain("100 ta lid taqsimlandi");
  });

  it("creates a round-robin rule with managers and stages", async () => {
    const { api, created } = fakeApi();
    const { container } = render(<App api={api} />);
    fireEvent.click(await screen.findByText("+ Yangi qoida"));
    // Inactive users are not offered.
    expect(container.querySelector('[data-user="14"]')).toBeNull();
    fireEvent.click(container.querySelector('[data-user="11"]')!);
    fireEvent.click(container.querySelector('[data-user="12"]')!);
    fireEvent.click(container.querySelector('[data-status="1002"]')!);
    fireEvent.click(container.querySelector('input[name="task_enabled"]')!);
    fireEvent.submit(container.querySelector("form")!);
    await waitFor(() => expect(created).toHaveLength(1));
    expect(created[0]).toMatchObject({
      pipeline_id: 100,
      status_ids: [1001, 1002],
      member_ids: [11, 12],
      mode: "round_robin",
      task_enabled: true,
      reassign_contacts: true,
      reassign_companies: true,
    });
    expect(await screen.findByText("Navbatdagi: Aziz")).toBeTruthy();
  });

  it("switches to Russian", async () => {
    const { api } = fakeApi();
    render(<App api={api} />);
    await screen.findByText("Lid taqsimlaş");
    fireEvent.click(screen.getByText("RU"));
    expect(await screen.findByText("Распределение лидов")).toBeTruthy();
  });

  it("validates a rule before saving", () => {
    const body = {
      name: "x", enabled: true, pipeline_id: 100, status_ids: [1001], on_create: true, on_move: false,
      mode: "round_robin", member_ids: [], workload_scope: "pipeline", skip_if_member: false, skip_idle: false, idle_minutes: 60,
      reassign_contacts: true, reassign_companies: true, task_enabled: false, task_text: "",
      task_type_id: 1, task_due_minutes: 60, note_enabled: false, note_text: "",
      only_online: false, accept_mode: "off", accept_seconds: 60, accept_rounds: 3, accept_fallback: "queue",
      accept_fallback_user_id: null, use_schedule: false, max_open_leads: null, max_open_tasks: null,
      active_days: [], active_from: null, active_to: null, shares: {}, reset_days: null,
      owner_first: false, conditions: [], move_pipeline_id: null, move_status_id: null,
    } as RuleBody;
    expect(validate(body)).toBe("rule.errors.managers");
    expect(validate({ ...body, member_ids: [11], accept_mode: "one", accept_fallback: "user" })).toBe("rule.errors.fallback_user");
    expect(validate({ ...body, member_ids: [11], on_create: false })).toBe("rule.errors.when");
    expect(validate({ ...body, member_ids: [11] })).toBeNull();
    expect(validate({ ...body, member_ids: [11], mode: "share" })).toBe("rule.errors.shares");
    expect(validate({ ...body, member_ids: [11], mode: "share", shares: { "11": 60 } })).toBeNull();
    expect(validate({ ...body, member_ids: [11], active_from: "09:00" })).toBe("rule.errors.hours");
    const ok = { ...body, member_ids: [11] };
    expect(validate({ ...ok, conditions: [{ field: "tag", op: "has", value: "" }] })).toBe("rule.errors.conditions");
    expect(validate({ ...ok, conditions: [{ field: "cf:501", op: "filled", value: "" }] })).toBeNull();
    expect(validate({ ...ok, move_pipeline_id: 100, move_status_id: 1001 })).toBe("rule.errors.move");
    expect(validate({ ...ok, move_pipeline_id: 100, move_status_id: 1002 })).toBeNull();
  });
});
