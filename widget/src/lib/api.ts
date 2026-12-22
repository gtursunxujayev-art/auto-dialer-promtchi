import { getLang } from "./i18n";
export type HttpMethod = "GET" | "POST" | "PUT" | "DELETE";

/** The widget's `self.$authorizedAjax`, as a promise: resolves with the JSON of a 2xx answer,
 * rejects with `{status, body}` otherwise (status 0 for a network failure). */
export type AuthorizedAjax = (opts: { url: string; method: HttpMethod; data?: unknown }) => Promise<unknown>;

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    /** The server\'s own words for the refusal, in the user\'s language, when it sent them. */
    readonly text: string | null = null,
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
  billing: Billing;
  pay_url: { uz: string; ru: string; en?: string };
  connection?: "public" | "private";
  reconnect?: boolean;
}
export interface DialSettings {
  timezone: string;
  /** Weekdays 1 (Monday) .. 7. */
  call_days: number[];
  call_from: string;
  call_to: string;
  max_attempts: number;
  retry_minutes: number;
  no_answer_pipeline_id: number | null;
  no_answer_status_id: number | null;
  no_answer_note: boolean;
  answered_pipeline_id: number | null;
  answered_status_id: number | null;
  /** own: managers call only their own leads; all: any lead in the stages they pick. */
  scope: "own" | "all";
  take_over: boolean;
  /** Who may start calling (empty: everyone). */
  user_ids: number[];
  order: "new" | "old";
  ring_seconds: number;
  /** The phone system to press when a number offers several (UTeL, onlinePBX ...); "" = the first. */
  phone_system: string;
}
/** [pipeline id, status id] */
export type Stage = [number, number];
/** Who a run calls: everyone, not called today, or no answer in the last 3, 7 or 30 days. */
export type Pick = "all" | "not_today" | "no_answer_3" | "no_answer_7" | "no_answer_30";
export interface Run {
  id: number;
  user_id: number;
  stages: Stage[];
  scope: "own" | "all";
  pick?: Pick;
  paused: boolean;
  started_at: string;
  ended_at: string | null;
}
export type CallResult = "pending" | "answered" | "no_answer" | "busy" | "failed" | "no_phone" | "unknown";
export interface Call {
  id: number;
  lead_id: number;
  contact_id: number | null;
  phone_tail: string;
  attempt: number;
  started_at: string;
  finished_at: string | null;
  result: CallResult;
  result_source: "note" | "manual" | "phone" | "timeout" | "check" | null;
  duration_s: number;
  action: string | null;
  how?: string | null;
  user_id?: number;
}
export interface NextLead {
  lead: { id: number; name: string; price: number | null; pipeline_id: number; status_id: number; responsible_user_id: number };
  contact: { id: number; name: string };
  phones: string[];
  attempt: number;
  max_attempts: number;
}
export interface Waiting {
  wait: "paused" | "hours" | "retry" | "empty" | "skipped";
  opens_at?: string | null;
  next_at?: string;
}
export type Next = NextLead | Waiting;
export interface UserStats {
  user_id: number;
  runs: number;
  minutes: number;
  calls: number;
  answered: number;
  not_answered: number;
  talk_s: number;
  given_up: number;
  no_phone: number;
  last_run_at: string | null;
}
export interface Stats {
  users: UserStats[];
  total: { runs: number; minutes: number; calls: number; answered: number; not_answered: number; talk_s: number; given_up: number };
  since: string;
  days: number;
  all: boolean;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function toApiError(failure: unknown): ApiError {
  if (isRecord(failure) && typeof failure.status === "number" && failure.status > 0) {
    const body = failure.body;
    const code = isRecord(body) && typeof body.detail === "string" ? body.detail : `http_${failure.status}`;
    const words = isRecord(body) && isRecord(body.message) ? body.message[getLang()] : null;
    return new ApiError(failure.status, code, typeof words === "string" && words ? words : null);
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
    connectPrivate: (keys: PrivateKeys) => call<{ ok: boolean; subdomain: string; reload?: boolean }>("POST", "/private/connect", keys),
    settings: () => call<{ settings: DialSettings; can_dial: boolean }>("GET", "/settings"),
    saveSettings: (body: DialSettings) => call<{ settings: DialSettings }>("PUT", "/settings", body),
    current: () => call<{ session: Run | null; call: Call | null }>("GET", "/dial/current"),
    start: (stages: Stage[], scope: "own" | "all", pick: Pick = "all") =>
      call<{ session: Run }>("POST", "/dial/sessions", { stages, scope, pick }),
    ping: (runId: number, paused?: boolean) =>
      call<{ session: Run }>("POST", `/dial/sessions/${runId}/ping`, paused === undefined ? {} : { paused }),
    stop: (runId: number) => call<{ ok: boolean }>("POST", `/dial/sessions/${runId}/stop`, {}),
    next: (runId: number) => call<Next>("POST", `/dial/sessions/${runId}/next`, {}),
    skip: (runId: number, leadId: number) => call<{ ok: boolean }>("POST", `/dial/sessions/${runId}/skip`, { lead_id: leadId }),
    startCall: (body: { session_id: number; lead_id: number; contact_id: number | null; phone: string }) =>
      call<{ call: Call }>("POST", "/dial/calls", body),
    checkCall: (id: number, lang: string) => call<{ call: Call }>("GET", `/dial/calls/${id}?lang=${lang}`),
    setHow: (id: number, how: string) => call<{ ok: boolean }>("POST", `/dial/calls/${id}/how`, { how }),
    setResult: (
      id: number,
      result: "answered" | "no_answer" | "busy" | "failed",
      lang: string,
      source: "manual" | "phone" = "manual",
      duration = 0,
    ) => call<{ call: Call }>("POST", `/dial/calls/${id}/result`, { result, lang, source, duration }),
    stats: (days: number, userId?: number) =>
      call<Stats>("GET", `/stats?days=${days}${userId ? `&user_id=${userId}` : ""}`),
    calls: async (limit = 50) => (await call<{ calls: Call[] }>("GET", `/calls?limit=${limit}`)).calls,
  };
}

export type Api = ReturnType<typeof createApi>;
