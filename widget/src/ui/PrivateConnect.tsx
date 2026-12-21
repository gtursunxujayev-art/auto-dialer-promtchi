import { useState } from "preact/hooks";
import { ApiError, type Api } from "../lib/api";
import { t, type TextKey } from "../lib/i18n";

/** Where amoCRM must send the private integration's authorization code: the same callback as
 * the public app, on this widget's backend. */
export function redirectUri(api: Api): string {
  return `${api.base}/oauth/amocrm/callback`;
}

const ERRORS = new Set(["bad_keys", "bad_secret", "other_integration", "bad_token", "bad_code", "other_account", "admin_only", "expired", "amo_unavailable", "token_or_code"]);

/** The screen always names the reason: the server's own refusal code, its words for a reason
 * newer than this file, else what kind of failure it was (no answer, a field the server could
 * not read, too many tries, a server fault). */
export function errorText(err: unknown): string {
  if (!(err instanceof ApiError)) return t("private.err.other");
  if (ERRORS.has(err.code)) return t(`private.err.${err.code}` as TextKey);
  if (err.text) return err.text;
  if (err.status === 0) return t("private.err.network");
  if (err.status === 422) return t("private.err.bad_input");
  if (err.status === 429) return t("private.err.rate");
  if (err.status >= 500) return t("private.err.server");
  return t("private.err.other");
}

/** The form a private integration shows: its id, secret key and a long-lived token (or a
 * 20-minute authorization code). The backend checks them with amoCRM and stores them encrypted
 * for this account only. */
export function PrivateConnect({
  api,
  reconnect = false,
  onConnected,
  onCancel,
}: {
  api: Api;
  reconnect?: boolean;
  onConnected: () => void;
  onCancel?: () => void;
}) {
  const [clientId, setClientId] = useState("");
  const [secret, setSecret] = useState("");
  const [token, setToken] = useState("");
  const [useCode, setUseCode] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // A <div>, not a <form>: amoCRM's settings modal is a form already, and a nested one (or the
  // Enter key) would submit amoCRM's own.
  async function submit() {
    const value = token.trim();
    if (!clientId.trim() || !secret.trim() || !value) {
      setError(t("private.err.token_or_code"));
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await api.connectPrivate({
        client_id: clientId.trim(),
        client_secret: secret.trim(),
        ...(useCode ? { auth_code: value } : { long_lived_token: value }),
      });
      onConnected();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div class="ld-card ld-stack ld-private" data-private>
      <div class="ld-h">{t("private.title")}</div>
      {reconnect && (
        <p class="ld-banner ld-banner--warn" role="alert">
          {t("private.reconnect")}
        </p>
      )}
      <p class="ld-muted">{t("private.intro")}</p>
      <ol class="ld-steps">
        <li>{t("private.step1")}</li>
        <li>
          {t("private.step2")}
          <div class="ld-copy">
            <span class="ld-label">{t("private.redirect")}</span>
            <code data-redirect>{redirectUri(api)}</code>
          </div>
        </li>
        <li>{t("private.step3")}</li>
      </ol>
      <label class="ld-field">
        <span class="ld-label">{t("private.client_id")}</span>
        <input
          class="ld-input"
          name="ld-int-id"
          type="text"
          autocomplete="off"
          data-lpignore="true"
          data-1p-ignore="true"
          data-form-type="other"
          spellcheck={false}
          value={clientId}
          onInput={(e) => setClientId((e.target as HTMLInputElement).value)}
        />
      </label>
      <label class="ld-field">
        <span class="ld-label">{t("private.secret")}</span>
        <input
          name="ld-int-key"
          // Not type="password": a password box makes the browser treat the form as a login and
          // fill a saved email and password into it, whatever autocomplete says. The text is
          // hidden with CSS (.ld-masked) instead.
          type="text"
          class="ld-input ld-masked"
          autocomplete="off"
          data-lpignore="true"
          data-1p-ignore="true"
          data-form-type="other"
          spellcheck={false}
          value={secret}
          onInput={(e) => setSecret((e.target as HTMLInputElement).value)}
        />
      </label>
      <label class="ld-field">
        <span class="ld-label">{t(useCode ? "private.code" : "private.token")}</span>
        <textarea
          class="ld-input"
          name="ld-int-token"
          autocomplete="off"
          data-lpignore="true"
          data-1p-ignore="true"
          rows={useCode ? 2 : 4}
          spellcheck={false}
          value={token}
          onInput={(e) => setToken((e.target as HTMLTextAreaElement).value)}
        />
      </label>
      <button type="button" class="ld-link" data-action="toggle-code" onClick={() => setUseCode(!useCode)}>
        {t(useCode ? "private.use_token" : "private.use_code")}
      </button>
      {error && (
        <p class="ld-error" role="alert">
          {error}
        </p>
      )}
      <div class="ld-actions">
        <button class="ld-btn ld-btn--primary" type="button" data-action="connect" disabled={busy} onClick={() => void submit()}>
          {t(busy ? "private.connecting" : "private.connect")}
        </button>
        {onCancel && (
          <button class="ld-btn" type="button" onClick={onCancel}>
            {t("common.cancel")}
          </button>
        )}
      </div>
    </div>
  );
}
