import { cleanup, waitFor } from "@testing-library/preact";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { createWidget, findRoot, onOwnPage } from "../src/index";
import { setLang } from "../src/lib/i18n";

/* eslint-disable @typescript-eslint/no-explicit-any */

/** A widget object as amoCRM makes it, with a server that does not know this account yet. */
function widget(code = "amo_autodial") {
  const W = createWidget((html: string) => html, { leftMenu: true }) as any;
  const self = new W();
  self.get_settings = () => ({ widget_code: code, path: "", version: "0.1.3" });
  self.$authorizedAjax = ({ error }: { error: (xhr: unknown) => void }) =>
    error({ status: 401, responseJSON: { detail: "not_connected" } });
  return self;
}

function modal(el: HTMLElement) {
  return {
    append(x: string | Node) {
      if (typeof x === "string") el.insertAdjacentHTML("beforeend", x);
      else el.appendChild(x);
    },
  };
}

beforeEach(() => {
  setLang("uz");
  document.body.innerHTML = "";
});
afterEach(cleanup);

describe("never a blank page", () => {
  it("finds its own work area, else any work area, else adds one to the page", () => {
    document.body.innerHTML = '<div id="page_holder"><div id="work-area-other"></div></div>';
    expect(findRoot("amo_autodial")?.id).toBe("work-area-other");
    document.body.innerHTML = '<div id="page_holder"></div>';
    const made = findRoot("amo_autodial");
    expect(made?.id).toBe("work-area-amo_autodial");
    expect(made?.parentElement?.id).toBe("page_holder");
    document.body.innerHTML = "";
    expect(findRoot("amo_autodial")).toBeNull();
  });

  it("knows its own left-menu page", () => {
    expect(onOwnPage("amo_autodial", "/widget_page/amo_autodial/autodial/main/")).toBe(true);
    expect(onOwnPage("amo_autodial", "/widget_page/another_code/autodial/main/")).toBe(true);
    expect(onOwnPage("amo_autodial", "/widget_page/other/x/")).toBe(false);
    expect(onOwnPage("amo_autodial", "/leads/")).toBe(false);
  });

  it("draws nothing on another widget's menu page", async () => {
    history.pushState({}, "", "/widget_page/other_widget/other/");
    document.body.innerHTML = '<div id="work-area-other_widget"></div>';
    widget().callbacks.initMenuPage({ location: "widget_page", item_code: "other" });
    await new Promise((r) => setTimeout(r, 50));
    expect(document.getElementById("work-area-other_widget")!.innerHTML).toBe("");
    history.pushState({}, "", "/");
  });

  it("shows the connect form on its own menu page whatever amoCRM passes", async () => {
    history.pushState({}, "", "/widget_page/amo_autodial/autodial/main/");
    document.body.innerHTML = '<div id="work-area-amo_autodial"></div>';
    widget().callbacks.initMenuPage({ location: "widget_page", item_code: "something_else" });
    const root = document.getElementById("work-area-amo_autodial")!;
    await waitFor(() => expect(root.querySelector('[name="ld-int-id"]')).not.toBeNull());
    expect(root.querySelector('input[type="password"]')).toBeNull();
    history.pushState({}, "", "/");
  });

  it("waits for the work area amoCRM draws a moment later", async () => {
    widget().callbacks.initMenuPage({ location: "widget_page", item_code: "autodial" });
    setTimeout(() => {
      document.body.innerHTML = '<div id="work-area-amo_autodial"></div>';
    }, 50);
    await waitFor(() => expect(document.querySelector('[name="ld-int-id"]')).not.toBeNull());
  });

  it("shows the connect form in the settings window", async () => {
    const body = document.createElement("div");
    document.body.appendChild(body);
    widget().callbacks.settings(modal(body));
    expect(body.textContent).toContain("Avto qöngiroq");
    await waitFor(() => expect(body.querySelector('[name="ld-int-id"]')).not.toBeNull());
    expect(body.querySelector('[name="ld-int-key"]')).not.toBeNull();
  });

  it("links to the widget page once connected", async () => {
    const self = widget();
    self.$authorizedAjax = ({ success }: { success: (body: unknown) => void }) => success({});
    const body = document.createElement("div");
    document.body.appendChild(body);
    self.callbacks.settings(modal(body));
    await waitFor(() => expect(body.querySelector("[data-connected] a")).not.toBeNull());
    expect(body.querySelector("[data-connected] a")!.getAttribute("href")).toMatch(/^\/settings\/widgets\/amo_\w+\/$/);
  });
});
