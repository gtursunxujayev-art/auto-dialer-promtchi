import { useEffect, useState } from "preact/hooks";
import { ApiError, type Api, type Discount, type LogItem, type Meta, type Rule, type RuleBody } from "../lib/api";
import { getLang, setLang, t, type Lang, type TextKey } from "../lib/i18n";
import { priceText } from "./Notice";
import { PrivateConnect } from "./PrivateConnect";
import { bodyOf, defaultRule, RuleEditor } from "./RuleEditor";
import { ReportTab } from "./ReportTab";
import { ScheduleTab } from "./ScheduleTab";

type Tab = "rules" | "schedule" | "log" | "stats";
type Editing = { id: number | null; body: RuleBody } | null;

function fmtDate(iso: string | null): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const p = (n: number) => String(n).padStart(2, "0");
  return `${p(d.getDate())}.${p(d.getMonth() + 1)}.${d.getFullYear()} ${p(d.getHours())}:${p(d.getMinutes())}`;
}

function userName(meta: Meta, id: number | null): string {
  if (!id) return "—";
  return meta.users.find((u) => u.id === id)?.name ?? `#${id}`;
}

function payUrl(meta: Meta, months?: number): string {
  const url = meta.pay_url[getLang()] ?? meta.pay_url.ru;
  return months ? `${url}${url.includes("?") ? "&" : "?"}months=${months}` : url;
}

/** One line per discount the owner gave: it applies only to a payment for exactly that plan. */
export function DiscountBanner({ meta }: { meta: Meta }) {
  const list: Discount[] = meta.billing.discounts ?? [];
  if (!meta.billing.enabled || !list.length) return null;
  return (
    <div class="ld-banner ld-banner--gift" data-discounts>
      {list.map((d) => (
        <div class="ld-row" key={d.months}>
          <span>
            {t("billing.discount", { percent: d.percent, months: d.months })}
            {d.ends_at ? " " + t("billing.discount_until", { date: fmtDate(d.ends_at).slice(0, 10) }) : ""}
          </span>
          <a class="ld-btn ld-btn--primary ld-btn--small" href={payUrl(meta, d.months)} target="_blank" rel="noopener">
            {t("billing.discount_pay", { months: d.months })}
          </a>
        </div>
      ))}
    </div>
  );
}

/** The admin turns off the auto-payment; the paid period still runs to its end. */
function CancelAutoPay({ api, meta, onChanged }: { api: Api; meta: Meta; onChanged: () => void }) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  const paidUntil = meta.billing.paid_until;
  const date = fmtDate(paidUntil).slice(0, 10);
  // In the grace days the paid period is over: turning off stops the widget at once.
  const ended = !paidUntil || new Date(paidUntil).getTime() <= Date.now();
  async function cancel() {
    setBusy(true);
    setError(false);
    try {
      await api.cancelBilling();
      setAsking(false);
      onChanged();
    } catch {
      setError(true);
    } finally {
      setBusy(false);
    }
  }
  if (!asking)
    return (
      <button type="button" class="ld-link" data-action="cancel-autopay" onClick={() => setAsking(true)}>
        {t("billing.cancel")}
      </button>
    );
  return (
    <div class="ld-confirm" data-confirm="cancel-autopay">
      <span>{ended ? t("billing.cancel_confirm_now") : t("billing.cancel_confirm", { date })}</span>
      <button type="button" class="ld-btn ld-btn--danger ld-btn--small" disabled={busy} onClick={cancel}>
        {t("common.yes")}
      </button>
      <button type="button" class="ld-btn ld-btn--small" disabled={busy} onClick={() => setAsking(false)}>
        {t("common.no")}
      </button>
      {error && <span class="ld-error">{t("billing.cancel_failed")}</span>}
    </div>
  );
}

/** A price rise ahead, on the widget page too (every user, until it starts). */
export function PriceBanner({ meta }: { meta: Meta }) {
  const change = meta.billing.price_change;
  if (!meta.billing.enabled || !change) return null;
  return (
    <div class="ld-banner" data-billing="price-change">
      <span>{priceText(change)}</span>
    </div>
  );
}

export function BillingBanner({ meta, api, onChanged }: { meta: Meta; api: Api; onChanged: () => void }) {
  const b = meta.billing;
  if (!b.enabled) return null;
  const pay = (key: TextKey = "billing.pay") => (
    <a class="ld-btn ld-btn--primary ld-btn--small" href={payUrl(meta)} target="_blank" rel="noopener">
      {t(key)}
    </a>
  );
  if (b.payment_failed)
    // Told until the account pays: in the grace days the widget still works, then it stops.
    return (
      <div class="ld-banner ld-banner--warn" role="alert" data-billing="payment-failed">
        <span>
          {b.active
            ? t("billing.past_due", { date: fmtDate(b.access_until ?? null) })
            : t("billing.stopped")}
        </span>
        {pay("billing.renew")}
        {b.active && meta.is_admin && <CancelAutoPay api={api} meta={meta} onChanged={onChanged} />}
      </div>
    );
  if (!b.active)
    return (
      <div class="ld-banner ld-banner--warn" role="alert">
        <span>{t(b.status === "trial_limit" ? "billing.trial_limit" : "billing.inactive", { n: b.trial_limit ?? 0 })}</span>
        {pay()}
      </div>
    );
  if (b.status === "trial")
    return (
      <div class="ld-banner">
        <span>
          {t("billing.trial", { date: fmtDate(b.trial_until) })}
          {b.trial_limit ? " " + t("billing.trial_used", { used: b.trial_used ?? 0, n: b.trial_limit }) : ""}
        </span>
        {pay()}
      </div>
    );
  if (b.status === "canceled")
    return (
      <div class="ld-banner" data-billing="canceled">
        <span>{t("billing.canceled", { date: fmtDate(b.paid_until).slice(0, 10) })}</span>
        {pay()}
      </div>
    );
  if (b.status === "active" && b.paid_until && meta.is_admin)
    return (
      <div class="ld-banner" data-billing="active">
        <span>{t("billing.active", { date: fmtDate(b.paid_until).slice(0, 10) })}</span>
        <CancelAutoPay api={api} meta={meta} onChanged={onChanged} />
      </div>
    );
  return null;
}

function RulesTab({ api, meta, onChanged }: { api: Api; meta: Meta; onChanged: () => void }) {
  const [rules, setRules] = useState<Rule[] | null>(null);
  const [editing, setEditing] = useState<Editing>(null);
  const [error, setError] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<number | null>(null);

  const load = () =>
    api
      .rules()
      .then(setRules)
      .catch(() => setError(t("common.error")));
  useEffect(() => {
    void load();
  }, []);

  async function save(body: RuleBody) {
    if (editing?.id) await api.updateRule(editing.id, body);
    else await api.createRule(body);
    setEditing(null);
    await load();
    onChanged();
  }

  async function toggleEnabled(rule: Rule) {
    try {
      await api.updateRule(rule.id, { ...bodyOf(rule), enabled: !rule.enabled });
      await load();
    } catch {
      setError(t("common.error"));
    }
  }

  // amoCRM's archive check rejects window.confirm, so the question is asked inside the card.
  async function remove(rule: Rule) {
    setConfirming(null);
    try {
      await api.deleteRule(rule.id);
      await load();
    } catch {
      setError(t("common.error"));
    }
  }

  async function move(index: number, delta: number) {
    if (!rules) return;
    const next = [...rules];
    const [item] = next.splice(index, 1);
    next.splice(index + delta, 0, item);
    setRules(next);
    try {
      await api.reorder(next.map((r) => r.id));
    } catch {
      setError(t("common.error"));
      await load();
    }
  }

  if (editing)
    return (
      <RuleEditor
        meta={meta}
        initial={editing.body}
        isNew={editing.id === null}
        loadQuality={editing.id !== null ? () => api.ruleQuality(editing.id as number) : undefined}
        onSave={save}
        onCancel={() => setEditing(null)}
      />
    );
  if (rules === null) return <p class="ld-muted">{error ?? t("common.loading")}</p>;

  return (
    <div class="ld-stack">
      {error && <p class="ld-error" role="alert">{error}</p>}
      {!meta.is_admin && <p class="ld-muted">{t("common.admin_only")}</p>}
      {meta.is_admin && (
        <div>
          <button class="ld-btn ld-btn--primary" data-action="add" onClick={() => setEditing({ id: null, body: defaultRule(meta) })}>
            + {t("rules.add")}
          </button>
        </div>
      )}
      {rules.length === 0 && <p class="ld-empty">{t("rules.empty")}</p>}
      {rules.length > 1 && <p class="ld-hint">{t("rules.order_hint")}</p>}
      {rules.map((rule, index) => {
        const pipeline = meta.pipelines.find((p) => p.id === rule.pipeline_id);
        const stages = (pipeline?.statuses ?? []).filter((s) => rule.status_ids.includes(s.id)).map((s) => s.name);
        return (
          <div key={rule.id} class={`ld-card ld-rule${rule.enabled ? "" : " ld-rule--off"}`} data-rule={rule.id}>
            <div class="ld-rule__head">
              <b class="ld-rule__name">{rule.name}</b>
              <span class={`ld-chip${rule.enabled ? " ld-chip--on" : ""}`}>
                {t(rule.enabled ? "rules.enabled" : "rules.disabled")}
              </span>
              <span class="ld-chip">{t(`rule.mode.${rule.mode}` as TextKey)}</span>
            </div>
            <div class="ld-rule__body">
              <div>
                <span class="ld-muted">{t("rules.stages")}: </span>
                {pipeline?.name ?? `#${rule.pipeline_id}`} → {stages.join(", ")}
              </div>
              <div>
                <span class="ld-muted">{t("rules.managers")}: </span>
                {rule.member_ids.map((id) => userName(meta, id)).join(", ")}
              </div>
              {rule.next_user_id && <div class="ld-muted">{t("rules.next", { name: userName(meta, rule.next_user_id) })}</div>}
            </div>
            {meta.is_admin && (
              <div class="ld-actions">
                <button class="ld-btn ld-btn--small" onClick={() => setEditing({ id: rule.id, body: bodyOf(rule) })}>
                  {t("common.edit")}
                </button>
                <button class="ld-btn ld-btn--small" onClick={() => toggleEnabled(rule)}>
                  {t(rule.enabled ? "rules.disabled" : "rules.enabled")}
                </button>
                <button class="ld-btn ld-btn--small" disabled={index === 0} onClick={() => move(index, -1)} aria-label="up">
                  ↑
                </button>
                <button class="ld-btn ld-btn--small" disabled={index === rules.length - 1} onClick={() => move(index, 1)} aria-label="down">
                  ↓
                </button>
                <button class="ld-btn ld-btn--small ld-btn--danger" onClick={() => setConfirming(rule.id)}>
                  {t("common.delete")}
                </button>
              </div>
            )}
            {meta.is_admin && confirming === rule.id && (
              <div class="ld-actions" role="alert" data-confirm={rule.id}>
                <span>{t("rules.confirm_delete", { name: rule.name })}</span>
                <button class="ld-btn ld-btn--small ld-btn--danger" data-action="confirm-delete" onClick={() => remove(rule)}>
                  {t("common.yes")}
                </button>
                <button class="ld-btn ld-btn--small" onClick={() => setConfirming(null)}>
                  {t("common.no")}
                </button>
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

function reasonText(item: LogItem): string {
  if (!item.reason) return "";
  if (item.reason === "partial") return t("log.reason.partial", { details: item.details ?? "" });
  const key = `log.reason.${item.reason}` as TextKey;
  const text = t(key);
  return text === key ? item.reason : text;
}

function LogTab({ api, meta }: { api: Api; meta: Meta }) {
  const [items, setItems] = useState<LogItem[] | null>(null);
  const [error, setError] = useState(false);
  useEffect(() => {
    api.log().then(setItems, () => setError(true));
  }, []);
  if (error) return <p class="ld-error">{t("common.error")}</p>;
  if (items === null) return <p class="ld-muted">{t("common.loading")}</p>;
  if (!items.length) return <p class="ld-empty">{t("log.empty")}</p>;
  const host = `https://${meta.subdomain}.amocrm.ru`;
  return (
    <table class="ld-table">
      <thead>
        <tr>
          <th>{t("log.time")}</th>
          <th>{t("log.lead")}</th>
          <th>{t("log.rule")}</th>
          <th>{t("log.manager")}</th>
          <th>{t("log.result")}</th>
        </tr>
      </thead>
      <tbody>
        {items.map((item) => {
          const extras = [
            item.contacts || item.companies ? t("log.extra", { contacts: item.contacts, companies: item.companies }) : "",
            item.task_created ? t("log.task") : "",
            item.note_created ? t("log.note") : "",
          ].filter(Boolean);
          return (
            <tr key={item.id}>
              <td>{fmtDate(item.created_at)}</td>
              <td>
                <a href={`${host}/leads/detail/${item.lead_id}`} target="_blank" rel="noopener">
                  #{item.lead_id}
                </a>
              </td>
              <td>{item.rule_name ?? "—"}</td>
              <td>{userName(meta, item.user_id)}</td>
              <td>
                <span class={`ld-status ld-status--${item.status}`}>{t(`log.status.${item.status}` as TextKey)}</span>
                {reasonText(item) && <span class="ld-muted"> · {reasonText(item)}</span>}
                {extras.length > 0 && <div class="ld-muted">{extras.join(", ")}</div>}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

/** How this account is connected; an admin of a private one can enter new keys. */
function Connection({ meta, onUpdate }: { meta: Meta; onUpdate: () => void }) {
  if (meta.connection !== "private") return null;
  return (
    <p class="ld-hint ld-connection" data-connection="private">
      {t("private.connected")}
      {meta.is_admin && (
        <>
          {" "}
          <button type="button" class="ld-link" data-action="update-keys" onClick={onUpdate}>
            {t("private.update")}
          </button>
        </>
      )}
    </p>
  );
}

export function App({ api }: { api: Api }) {
  const [meta, setMeta] = useState<Meta | null>(null);
  const [failed, setFailed] = useState(false);
  // The widget runs in a private integration this backend has no keys for yet.
  const [needsKeys, setNeedsKeys] = useState(false);
  const [editKeys, setEditKeys] = useState(false);
  const [tab, setTab] = useState<Tab>("rules");
  const [lang, setLangState] = useState<Lang>(getLang());

  const loadMeta = () =>
    api.meta().then(
      (m) => {
        setMeta(m);
        setNeedsKeys(false);
        setFailed(false);
      },
      (err) => {
        if (err instanceof ApiError && err.status === 401 && err.code === "not_connected") setNeedsKeys(true);
        else setFailed(true);
      },
    );
  const connected = () => {
    setEditKeys(false);
    void loadMeta();
  };
  useEffect(() => {
    void loadMeta();
  }, []);

  function switchLang(next: Lang) {
    setLang(next);
    setLangState(next);
  }

  return (
    <div class="ld-root" data-lang={lang} key={lang}>
      <header class="ld-header">
        <div>
          <h2 class="ld-title">{t("app.title")}</h2>
          <p class="ld-muted">{t("app.subtitle")}</p>
        </div>
        <div class="ld-lang" role="group">
          {(["uz", "ru", "en"] as const).map((code) => (
            <button
              key={code}
              type="button"
              class={`ld-lang__btn${code === lang ? " ld-lang__btn--on" : ""}`}
              onClick={() => switchLang(code)}
            >
              {code.toUpperCase()}
            </button>
          ))}
        </div>
      </header>
      {failed && <p class="ld-error">{t("common.error")}</p>}
      {needsKeys && <PrivateConnect api={api} onConnected={connected} />}
      {!meta && !failed && !needsKeys && <p class="ld-muted">{t("common.loading")}</p>}
      {meta && ((meta.is_admin && editKeys) || (meta.connection === "private" && meta.reconnect)) && (
        <PrivateConnect
          api={api}
          reconnect={!!meta.reconnect}
          onConnected={connected}
          onCancel={meta.reconnect ? undefined : () => setEditKeys(false)}
        />
      )}
      {meta && (
        <>
          <Connection meta={meta} onUpdate={() => setEditKeys(true)} />
          <BillingBanner meta={meta} api={api} onChanged={loadMeta} />
          <PriceBanner meta={meta} />
          <DiscountBanner meta={meta} />
          <nav class="ld-tabs">
            {(["rules", "schedule", "log", "stats"] as const).map((name) => (
              <button
                key={name}
                type="button"
                class={`ld-tab${tab === name ? " ld-tab--on" : ""}`}
                data-tab={name}
                onClick={() => setTab(name)}
              >
                {t(`tab.${name}` as TextKey)}
              </button>
            ))}
          </nav>
          {tab === "rules" && <RulesTab api={api} meta={meta} onChanged={loadMeta} />}
          {tab === "schedule" && <ScheduleTab api={api} meta={meta} />}
          {tab === "log" && <LogTab api={api} meta={meta} />}
          {tab === "stats" && <ReportTab api={api} meta={meta} />}
        </>
      )}
    </div>
  );
}
