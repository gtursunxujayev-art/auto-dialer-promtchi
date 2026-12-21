import { render } from "preact";
import { createApi, type Api, type AuthorizedAjax } from "./lib/api";
import { esc } from "./lib/esc";
import { t } from "./lib/i18n";
import { Dialer } from "./lib/dialer";
import { App } from "./ui/App";
import { mountPanel } from "./ui/DialerPanel";
import { checkPaymentNotice, watchNotice } from "./ui/Notice";
import { SettingsModal } from "./ui/SettingsModal";

// Replaced by scripts/build.mjs from DIAL_API_BASE.
const API_BASE = "__API_BASE_URL__";

/** The left-menu section code in manifest.json. */
export const MENU_ITEM = "autodial";

/* eslint-disable @typescript-eslint/no-explicit-any */
type WidgetSelf = any;

/** The install modal's note (an amoCRM template string, so every text is escaped). */
export function installNoteHtml(): string {
  return (
    '<div class="ld-root ld-note">' +
    `<div class="ld-note__title">${esc(t("install.title"))}</div>` +
    `<p class="ld-muted">${esc(t("install.note"))}</p>` +
    "</div>"
  );
}

/** Renders the page into `root`; returns the unmount. */
export function mountApp(root: HTMLElement, api: Api, dialer: Dialer): () => void {
  root.textContent = "";
  render(<App api={api} dialer={dialer} />, root);
  return () => render(null, root);
}

// One calling run per page: amoCRM may make the widget object more than once.
let sharedDialer: Dialer | undefined;
function dialerFor(api: Api): Dialer {
  if (!sharedDialer) {
    sharedDialer = new Dialer(api);
    mountPanel(sharedDialer);
    void sharedDialer.resume();
  }
  return sharedDialer;
}

function authorizedAjax(self: WidgetSelf): AuthorizedAjax {
  return ({ url, method, data }) =>
    new Promise((resolve, reject) => {
      self.$authorizedAjax({
        url,
        method,
        dataType: "json",
        contentType: "application/json",
        data: data === undefined ? undefined : JSON.stringify(data),
        success: resolve,
        error: (xhr: { status: number; responseJSON?: unknown }) =>
          reject({ status: xhr.status, body: xhr.responseJSON ?? null }),
      });
    });
}

/** amoCRM does not reliably attach the archive's style.css, so the build puts the styles in
 * script.js and the widget adds them once per page. */
export function ensureStyles(settings: { path?: string; version?: string } | undefined, css: string = __DIAL_CSS__): void {
  const id = "autodial-style";
  if (document.getElementById(id)) return;
  if (css) {
    const style = document.createElement("style");
    style.id = id;
    style.textContent = css;
    document.head.appendChild(style);
    return;
  }
  if (!settings?.path) return;
  const link = document.createElement("link");
  link.id = id;
  link.rel = "stylesheet";
  link.href = `${settings.path}/style.css?v=${encodeURIComponent(settings.version ?? "")}`;
  document.head.appendChild(link);
}

/** The AMD module's value: a constructor, as amoCRM calls `new` on it. */
export function createWidget($: any, options: { leftMenu: boolean } = { leftMenu: __DIAL_LEFT_MENU__ }) {
  return function Widget(this: WidgetSelf) {
    // eslint-disable-next-line @typescript-eslint/no-this-alias
    const self = this;
    let api: Api | undefined;
    let unmount: (() => void) | undefined;
    let settingsRoot: HTMLElement | undefined;

    function showApp(): void {
      ensureStyles(self.get_settings?.());
      const root = document.getElementById(`work-area-${self.get_settings().widget_code}`);
      if (!root) return;
      unmount?.();
      api = api ?? createApi(authorizedAjax(self), API_BASE);
      unmount = mountApp(root, api, dialerFor(api));
    }

    function paymentNotice(): void {
      api = api ?? createApi(authorizedAjax(self), API_BASE);
      void checkPaymentNotice(api).catch(() => undefined);
      watchNotice(api);
    }

    function calling(): void {
      api = api ?? createApi(authorizedAjax(self), API_BASE);
      dialerFor(api);
    }

    self.callbacks = {
      init() {
        ensureStyles(self.get_settings?.());
        // Every page ("everywhere" in manifest.json): a failed auto-payment is told to every
        // user (one window, and amoCRM's bell); a payment that went through in admins' bell.
        paymentNotice();
        // Every page: the calling panel, and the manager's open run picked up again (a page
        // load in the middle of a run: the lead card that was being opened, a reload).
        calling();
        return true;
      },
      bind_actions() {
        return true;
      },
      render() {
        return true;
      },
      settings($modalBody: any) {
        ensureStyles(self.get_settings?.());
        const note = document.createElement("div");
        note.innerHTML = installNoteHtml();
        const root = document.createElement("div");
        $modalBody.append(note, root);
        if (settingsRoot) render(null, settingsRoot);
        settingsRoot = root;
        api = api ?? createApi(authorizedAjax(self), API_BASE);
        // A private integration's keys go here: the window amoCRM opens right after the install.
        render(<SettingsModal api={api} code={String(self.get_settings?.()?.widget_code ?? "")} />, root);
        return true;
      },
      advancedSettings() {
        showApp();
        return true;
      },
      initMenuPage(params?: { item_code?: string }) {
        if (options.leftMenu && params?.item_code === MENU_ITEM) showApp();
        return true;
      },
      onSave() {
        return true;
      },
      destroy() {
        if (settingsRoot) render(null, settingsRoot);
        settingsRoot = undefined;
        unmount?.();
        unmount = undefined;
        api = undefined;
      },
    };
    return self;
  };
}
