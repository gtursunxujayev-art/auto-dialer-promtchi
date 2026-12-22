import { Component, render, type ComponentChildren } from "preact";
import { createApi, type Api, type AuthorizedAjax } from "./lib/api";
import { esc } from "./lib/esc";
import { t } from "./lib/i18n";
import { Dialer } from "./lib/dialer";
import { App, SettingsConnect } from "./ui/App";
import { mountPanel } from "./ui/DialerPanel";
import { checkPaymentNotice, watchNotice } from "./ui/Notice";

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

type Report = (event: string, detail?: string) => void;

/** A drawing error shows its message instead of a blank page, and is reported to the server. */
export class Guard extends Component<{ report: Report; children: ComponentChildren }, { failed: string | null }> {
  state = { failed: null as string | null };
  componentDidCatch(error: unknown) {
    const text = error instanceof Error ? `${error.name}: ${error.message}` : String(error);
    this.props.report("render_error", text.slice(0, 280));
    this.setState({ failed: text });
  }
  render() {
    if (this.state.failed)
      return (
        <div class="ld-root">
          <p class="ld-error" data-render-error>
            {t("common.error")} ({this.state.failed})
          </p>
        </div>
      );
    return this.props.children;
  }
}

/** Renders the page into `root`; returns the unmount. */
export function mountApp(root: HTMLElement, api: Api, dialer: Dialer, report: Report = () => undefined): () => void {
  root.textContent = "";
  render(
    <Guard report={report}>
      <App api={api} dialer={dialer} />
    </Guard>,
    root,
  );
  return () => render(null, root);
}

/** Where a page area is and whether a person can see it (for the self-report). */
export function describe(el: Element | null): string {
  if (!el) return "none";
  const box = (el as HTMLElement).getBoundingClientRect?.();
  const style = el.ownerDocument.defaultView?.getComputedStyle(el);
  const size = box ? `${Math.round(box.width)}x${Math.round(box.height)}` : "?";
  return `${el.tagName.toLowerCase()}#${el.id || "-"}.${(el as HTMLElement).className || "-"} ${size} display=${style?.display ?? "?"} vis=${style?.visibility ?? "?"} kids=${el.childElementCount}`;
}

/** The page area amoCRM gives the widget. Its own `#work-area-<code>` first; amoCRM has drawn
 * the left-menu page of a private integration without it, so then any work area, else a box
 * added to the page, so the widget never leaves a blank page. */
export function findRoot(code: string, doc: Document = document): HTMLElement | null {
  const own = doc.getElementById(`work-area-${code}`);
  if (own) return own;
  const any = doc.querySelector<HTMLElement>('[id^="work-area"], .work-area');
  if (any) return any;
  const holder = doc.getElementById("page_holder") ?? doc.querySelector<HTMLElement>("#work_area, .content__wrapper");
  if (!holder) return null;
  const box = doc.createElement("div");
  box.id = `work-area-${code}`;
  holder.appendChild(box);
  return box;
}

/** True on this widget's own left-menu page: `/widget_page/<code>/<MENU_ITEM>/...`. A private
 * integration's code may differ from what `get_settings()` says, so our section's name counts. */
export function onOwnPage(code: string, path: string = location.pathname): boolean {
  if (!path.startsWith("/widget_page/")) return false;
  const parts = path.split("/");
  return parts[2] === code || parts[3] === MENU_ITEM;
}

// One calling run per page: amoCRM may make the widget object more than once.
let sharedDialer: Dialer | undefined;
function dialerFor(api: Api): Dialer {
  if (!sharedDialer) {
    sharedDialer = new Dialer(api);
    mountPanel(sharedDialer, document, api);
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

    let shownIn: HTMLElement | undefined;
    /** Renders the page; amoCRM may draw the area a moment after the callback, so it waits up
     * to 5 seconds for it. */
    /** Tells the server what the widget saw while drawing (no data about leads or people). */
    function report(event: string, detail = ""): void {
      try {
        void authorizedAjax(self)({ url: `${API_BASE}/widget/api/diag`, method: "POST", data: { event, detail: detail.slice(0, 300) } }).catch(
          () => undefined,
        );
      } catch {
        // the self-report must never break the page
      }
    }

    function showApp(tries = 25, from = "?"): void {
      ensureStyles(self.get_settings?.());
      const code = String(self.get_settings?.()?.widget_code ?? "");
      const root = findRoot(code);
      if (!root) {
        if (tries > 0) setTimeout(() => showApp(tries - 1, from), 200);
        else report("no_root", `${from} code=${code} path=${location.pathname} areas=${Array.from(document.querySelectorAll('[id^="work-area"]')).map((e) => e.id).join(",") || "none"}`);
        return;
      }
      if (root === shownIn && root.isConnected && root.childElementCount) return;
      unmount?.();
      api = api ?? createApi(authorizedAjax(self), API_BASE);
      try {
        unmount = mountApp(root, api, dialerFor(api), report);
      } catch (error) {
        report("mount_error", `${from} ${error instanceof Error ? error.message : String(error)}`);
        return;
      }
      shownIn = root;
      report("drawn", `${from} code=${code} own=${root.id === `work-area-${code}`} ${describe(root)}`);
      // amoCRM may redraw the area after the callback: check the page is still there.
      setTimeout(() => {
        const ours = root.querySelector(".ld-root");
        report("after_3s", `${from} attached=${root.isConnected} ours=${ours ? describe(ours) : "gone"} area=${describe(root)}`);
      }, 3000);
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
        // A private integration's left-menu page: amoCRM may not call initMenuPage there.
        if (options.leftMenu && onOwnPage(String(self.get_settings?.()?.widget_code ?? "")))
          setTimeout(() => showApp(25, "init"), 0);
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
        $modalBody.append(installNoteHtml() || $("<div>"));
        // The connect form right in the settings window: where an admin looks first after
        // uploading the archive of a private integration.
        const box = document.createElement("div");
        $modalBody.append(box);
        api = api ?? createApi(authorizedAjax(self), API_BASE);
        render(<SettingsConnect api={api} code={String(self.get_settings?.()?.widget_code ?? "")} />, box);
        return true;
      },
      advancedSettings() {
        showApp(25, "advanced");
        return true;
      },
      initMenuPage(params?: { item_code?: string }) {
        // Our section ("autodial" in manifest.json), or our own address: a private integration's
        // page may come with another code or none. Never another widget's page.
        const code = String(self.get_settings?.()?.widget_code ?? "");
        report("menu_called", `item=${params?.item_code ?? "-"} path=${location.pathname}`);
        if (options.leftMenu && (params?.item_code === MENU_ITEM || onOwnPage(code))) showApp(25, "menu");
        return true;
      },
      onSave() {
        return true;
      },
      destroy() {
        unmount?.();
        unmount = undefined;
        api = undefined;
      },
    };
    return self;
  };
}
