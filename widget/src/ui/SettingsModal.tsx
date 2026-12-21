import { useEffect, useState } from "preact/hooks";
import { ApiError, type Api } from "../lib/api";
import { t } from "../lib/i18n";
import { PrivateConnect } from "./PrivateConnect";

/** The widget's own page in amoCRM (its advanced settings): a private integration has no
 * left-menu item, so this is where its users find the widget. */
export function pageUrl(code: string): string {
  return `/settings/widgets/${encodeURIComponent(code)}/`;
}

/** Below the note in amoCRM's widget window: the keys form while this backend does not know
 * the account's private integration (the first place an admin looks after installing it), then
 * a button to the widget's page. Nothing else: a public install needs nothing here. */
export function SettingsModal({ api, code }: { api: Api; code: string }) {
  const [state, setState] = useState<"loading" | "keys" | "ready" | "none">("loading");
  useEffect(() => {
    api.meta().then(
      () => setState("ready"),
      (err) =>
        setState(err instanceof ApiError && err.status === 401 && err.code === "not_connected" ? "keys" : "none"),
    );
  }, []);
  if (state === "keys")
    return (
      <div class="ld-root" data-settings-keys>
        <PrivateConnect api={api} onConnected={() => setState("ready")} />
      </div>
    );
  if (state !== "ready" || !code) return null;
  return (
    <div class="ld-root ld-actions" data-settings-ready>
      <a class="ld-btn ld-btn--primary" href={pageUrl(code)} data-action="open-page">
        {t("install.open")}
      </a>
    </div>
  );
}
