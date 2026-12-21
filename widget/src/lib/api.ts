export type HttpMethod = "GET" | "POST" | "PUT" | "DELETE";

/** The widget's `self.$authorizedAjax`, as a promise: resolves with the JSON of a 2xx answer,
 * rejects with `{status, body}` otherwise (status 0 for a network failure). */
export type AuthorizedAjax = (opts: { url: string; method: HttpMethod; data?: unknown }) => Promise<unknown>;

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
  ) {
    super(`${status} ${code}`);
    this.name = "ApiError";
  }
}

export interface User {
  id: number;
  name: string;
  active: boolean;
  is_admin: boolean;
}
export interface Status {
  id: number;
  name: string;
  color?: string | null;
  closed: boolean;
}
export interface Pipeline {
  id: number;
  name: string;
  statuses: Status[];
}
export interface Billing {
  enabled: boolean;
  active: boolean;
  status: string;
  paid_until: string | null;
  trial_until: string | null;
  trial_used?: number | null;
  trial_limit?: number | null;
  /** Discounts the owner gave this account: valid only when paying for exactly `months`. */
  discounts?: Discount[];
  /** Set while a declined renewal is retried: the widget works until then. */
  access_until?: string | null;
  /** The auto-payment failed: shown until the account pays (or uninstalls). */
  payment_failed?: boolean;
  /** A price rise ahead: the old price is kept until `from`. */
  price_change?: PriceChange | null;
}
export interface PriceChange {
  period_months: number;
  old_amount_uzs: number;
  new_amount_uzs: number;
  from: string;
}
/** The failed-payment notice every user sees once per amoCRM session. */
export interface Notice {
  show: boolean;
  /** True in the grace days (the widget still works), false once it has stopped. */
  active?: boolean;
  access_until?: string | null;
  is_admin?: boolean;
  pay_url?: { uz: string; ru: string; en?: string };
  price_change?: PriceChange | null;
  /** The period that was not renewed: names this failure (told once per user). */
  paid_until?: string | null;
  /** A payment (first one or a renewal) in the last days: told in the admins' bell once. */
  paid?: { until: string } | null;
}
export interface Discount {
  months: 1 | 3 | 6 | 12;
  percent: number;
  ends_at: string | null;
}
/** Keys of the account's own private integration, typed into the widget. */
export interface PrivateKeys {
  client_id: string;
  client_secret: string;
  long_lived_token?: string;
  auth_code?: string;
}
export interface Meta {
  subdomain: string;
  is_admin: boolean;
  user_id: number;
  users: User[];
  pipelines: Pipeline[];
  task_types: { id: number; name: string }[];
  billing: Billing;
  pay_url: { uz: string; ru: string; en?: string };
  webhook_error: string | null;
  connection?: "public" | "private";
  reconnect?: boolean;
  /** Lead fields for rule conditions (an older server sends none). */
  lead_fields?: LeadField[];
}
export interface RuleBody {
  name: string;
  enabled: boolean;
  pipeline_id: number;
  status_ids: number[];
  on_create: boolean;
  on_move: boolean;
  mode: "round_robin" | "workload" | "quality" | "share";
  member_ids: number[];
  workload_scope: "pipeline" | "all";
  skip_if_member: boolean;
  skip_idle: boolean;
  idle_minutes: number;
  reassign_contacts: boolean;
  reassign_companies: boolean;
  task_enabled: boolean;
  task_text: string;
  task_type_id: number;
  task_due_minutes: number;
  note_enabled: boolean;
  note_text: string;
  /** Only reps with Kommo/amoCRM open who did not switch themselves off. */
  only_online: boolean;
  /** off | all (shown to every rep, first to accept) | one (one rep at a time, passed on). */
  accept_mode: "off" | "all" | "one";
  accept_seconds: number;
  accept_rounds: number;
  accept_fallback: "queue" | "user" | "keep";
  accept_fallback_user_id: number | null;
  /** Only reps on shift now (the Schedule tab). */
  use_schedule: boolean;
  max_open_leads: number | null;
  max_open_tasks: number | null;
  /** Weekdays 1 (Monday) .. 7; empty = every day. */
  active_days: number[];
  active_from: string | null;
  active_to: string | null;
  /** mode "share": percent per rep id. */
  shares: Record<string, number>;
  reset_days: number | null;
  /** A repeat client goes to the rep who owns its contact (else company), when free. */
  owner_first: boolean;
  /** All must hold: tag has/not_has, price gte/lte, cf:<id> equals/not_equals/contains/filled/empty. */
  conditions: Condition[];
  /** After the lead is given, move it to this stage. */
  move_pipeline_id: number | null;
  move_status_id: number | null;
}
export interface Condition {
  field: string;
  op: string;
  value: string;
}
export interface LeadField {
  id: number;
  name: string;
  type: string;
  code?: string | null;
  enums: { id: number; value: string }[];
}
export interface RepReport {
  user_id: number;
  assigned: number;
  accepted: number;
  client_owner: number;
  offers: number;
  missed: number;
  declined: number;
  avg_accept_seconds: number | null;
  share: number;
}
export interface Report {
  days: number;
  from: string;
  timezone: string;
  totals: { assigned: number; skipped: number; failed: number; waiting: number };
  reps: RepReport[];
  rules: { rule_id: number | null; rule_name: string | null; assigned: number; skipped: number; failed: number }[];
  per_day: { date: string; assigned: number }[];
}
/** ["09:00", "18:00"] */
export type Hours = [string, string];
export interface RepSchedule {
  kind: "week" | "shift";
  week?: Record<string, Hours[]>;
  shift?: { start: string; on: number; off: number; hours: Hours[] };
  /** Single dates (YYYY-MM-DD): [] = day off, or other hours. */
  days?: Record<string, Hours[]>;
}
export interface Schedules {
  timezone: string;
  schedules: Record<string, RepSchedule>;
}
/** A lead waiting for this rep's accept. */
export interface Offer {
  id: number;
  lead_id: number;
  lead_name: string;
  price: number | null;
  rule_name: string;
  expires_at: string;
  seconds_left: number;
}
export interface Pulse {
  offers: Offer[];
  away: boolean;
  /** Show the rep's own "taking leads" switch (a rule they are in needs it). */
  switch: boolean;
  poll_seconds: number;
}
export interface RepQuality {
  user_id: number;
  calls: number;
  talk_minutes: number;
  tasks_done: number;
  overdue: number;
  new_leads: number;
  fast_share: number | null;
  score: number;
  weight: number;
  given_24h: number;
}
export interface RuleQuality {
  known: boolean;
  window_days: number;
  reps: RepQuality[];
}
export interface Rule extends RuleBody {
  id: number;
  position: number;
  last_user_id: number | null;
  next_user_id: number | null;
}
export interface LogItem {
  id: number;
  created_at: string;
  lead_id: number;
  rule_name: string | null;
  user_id: number | null;
  status: "assigned" | "skipped" | "failed";
  reason: string | null;
  contacts: number;
  companies: number;
  task_created: boolean;
  note_created: boolean;
  details: string | null;
}
export interface Stats {
  today: Record<string, number>;
  week: Record<string, number>;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function toApiError(failure: unknown): ApiError {
  if (isRecord(failure) && typeof failure.status === "number" && failure.status > 0) {
    const body = failure.body;
    const code = isRecord(body) && typeof body.detail === "string" ? body.detail : `http_${failure.status}`;
    return new ApiError(failure.status, code);
  }
  return new ApiError(0, "network");
}

export function createApi(ajax: AuthorizedAjax, base: string) {
  const root = `${base.replace(/\/+$/, "")}/widget/api`;

  async function call<T>(method: HttpMethod, path: string, data?: unknown): Promise<T> {
    const opts = data === undefined ? { url: root + path, method } : { url: root + path, method, data };
    try {
      return (await ajax(opts)) as T;
    } catch (failure) {
      throw toApiError(failure);
    }
  }

  return {
    /** The backend's address: the private integration's redirect URI is built from it. */
    base: base.replace(/\/+$/, ""),
    meta: () => call<Meta>("GET", "/meta"),
    notice: () => call<Notice>("GET", "/notice"),
    cancelBilling: () => call<{ billing: Billing }>("POST", "/billing/cancel"),
    connectPrivate: (keys: PrivateKeys) => call<{ ok: boolean; subdomain: string }>("POST", "/private/connect", keys),
    rules: async () => (await call<{ rules: Rule[] }>("GET", "/rules")).rules,
    createRule: (body: RuleBody) => call<Rule>("POST", "/rules", body),
    updateRule: (id: number, body: RuleBody) => call<Rule>("PUT", `/rules/${id}`, body),
    deleteRule: (id: number) => call<{ ok: boolean }>("DELETE", `/rules/${id}`),
    reorder: (ruleIds: number[]) => call<{ ok: boolean }>("PUT", "/rules-order", { rule_ids: ruleIds }),
    log: async (limit = 100) => (await call<{ items: LogItem[] }>("GET", `/log?limit=${limit}`)).items,
    stats: () => call<Stats>("GET", "/stats"),
    report: (days: number) => call<Report>("GET", `/report?days=${days}`),
    ruleQuality: (id: number) => call<RuleQuality>("GET", `/rules/${id}/quality`),
    schedules: () => call<Schedules>("GET", "/schedules"),
    saveSchedules: (body: Schedules) => call<Schedules>("PUT", "/schedules", body),
    pulse: () => call<Pulse>("POST", "/pulse", {}),
    setAway: (away: boolean) => call<{ away: boolean }>("POST", "/presence", { away }),
    acceptOffer: (id: number) => call<{ ok: boolean; result: string; lead_id: number }>("POST", `/offers/${id}/accept`, {}),
    declineOffer: (id: number) => call<{ ok: boolean; result: string }>("POST", `/offers/${id}/decline`, {}),
  };
}

export type Api = ReturnType<typeof createApi>;
