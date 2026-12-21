import { useEffect, useState } from "preact/hooks";
import { ApiError, type Api, type Discount, type Meta } from "../lib/api";
import type { Dialer } from "../lib/dialer";
import { fmtDate } from "../lib/format";
import { getLang, setLang, t, type Lang, type TextKey } from "../lib/i18n";
import { CallTab } from "./CallTab";
import { priceText } from "./Notice";
import { errorText, PrivateConnect } from "./PrivateConnect";
import { SettingsTab } from "./SettingsTab";
import { StatsTab } from "./StatsTab";

type Tab = "call" | "stats" | "settings";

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
        <span>{t("billing.inactive")}</span>
        {pay()}
      </div>
    );
  if (b.status === "trial")
    return (
      <div class="ld-banner">
        <span>{t("billing.trial", { date: fmtDate(b.trial_until) })}</span>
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

/** In amoCRM's settings window: the connect form while this account has no keys here, else
 * where the widget opens. It always shows something, never an empty window. */
export function SettingsConnect({ api, code = "" }: { api: Api; code?: string }) {
  const [state, setState] = useState<"loading" | "keys" | "ok" | "failed">("loading");
  const [why, setWhy] = useState("");
  const load = () =>
    api.meta().then(
      () => setState("ok"),
      (err) => {
        if (err instanceof ApiError && err.status === 401 && err.code === "not_connected") return setState("keys");
        setWhy(errorText(err));
        setState("failed");
      },
    );
  useEffect(() => {
    void load();
  }, []);
  return (
    <div class="ld-root ld-settings-connect" data-connect={state}>
      {state === "loading" && <p class="ld-muted">{t("common.loading")}</p>}
      {state === "keys" && <PrivateConnect api={api} onConnected={() => setState("ok")} />}
      {state === "ok" && (
        <p class="ld-hint" data-connected>
          {t("install.connected")}
          {code && (
            <>
              {" "}
              <a class="ld-link" href={`/settings/widgets/${encodeURIComponent(code)}/`}>
                {t("install.open")}
              </a>
            </>
          )}
        </p>
      )}
      {state === "failed" && <p class="ld-error">{why}</p>}
    </div>
  );
}

export function App({ api, dialer }: { api: Api; dialer: Dialer }) {
  const [meta, setMeta] = useState<Meta | null>(null);
  const [failed, setFailed] = useState<string | false>(false);
  // The widget runs in a private integration this backend has no keys for yet.
  const [needsKeys, setNeedsKeys] = useState(false);
  const [editKeys, setEditKeys] = useState(false);
  const [tab, setTab] = useState<Tab>("call");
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
        else setFailed(errorText(err));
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
      {failed && <p class="ld-error">{failed}</p>}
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
            {(["call", "stats", "settings"] as const).map((name) => (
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
          {tab === "call" && <CallTab api={api} meta={meta} dialer={dialer} />}
          {tab === "stats" && <StatsTab api={api} meta={meta} />}
          {tab === "settings" && <SettingsTab api={api} meta={meta} />}
        </>
      )}
    </div>
  );
}
