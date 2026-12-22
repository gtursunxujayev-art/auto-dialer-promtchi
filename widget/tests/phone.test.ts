import { afterEach, describe, expect, it } from "vitest";
import { findCallItem, findNumber, onLeadCard, pressCall, tail9 } from "../src/lib/phone";

afterEach(() => {
  document.body.innerHTML = "";
});

describe("phone", () => {
  it("compares numbers by their last 9 digits", () => {
    expect(tail9("+998 (90) 123-45-67")).toBe("901234567");
    expect(tail9("901234567")).toBe("901234567");
  });

  it("finds the number in the lead card", () => {
    document.body.innerHTML = `
      <div class="control-phone__formatted">+998 91 000 00 00</div>
      <div class="control-phone__formatted" id="want">+998 (90) 123-45-67</div>`;
    expect(findNumber(document, "998901234567")?.id).toBe("want");
    expect(findNumber(document, "998935555555")).toBeNull();
  });

  it("clicks the number, then the phone system's call item", async () => {
    document.body.innerHTML = `<div class="control-phone__formatted" id="num">+998 90 123 45 67</div>`;
    let called = false;
    document.getElementById("num")!.addEventListener("click", () => {
      const tips = document.createElement("ul");
      tips.className = "tips";
      tips.innerHTML = `<li class="tips-item">Написать</li><li class="tips-item" id="call">Позвонить через Sipuni</li>`;
      document.body.appendChild(tips);
      document.getElementById("call")!.addEventListener("click", () => (called = true));
    });
    expect(await pressCall(document, "+998901234567", 500)).toBe("tips");
    expect(called).toBe(true);
    expect(findCallItem(document)?.id).toBe("call");
  });

  it("presses the phone system the admin named when a number offers several", () => {
    document.body.innerHTML = `
      <ul class="tips"><li class="tips-item" id="pbx">Позвонить через onlinePBX</li>
      <li class="tips-item" id="utel">Позвонить через UTeL</li></ul>`;
    expect(findCallItem(document, "utel")?.id).toBe("utel");
    expect(findCallItem(document, "")?.id).toBe("pbx");
    expect(findCallItem(document, "Zadarma")?.id).toBe("pbx");
  });

  it("presses the phone system's item when amoCRM shows only its name (several phone systems)", async () => {
    // As read from a live najotnur01 lead card (UTeL + onlinePBX installed), 2026-12-22.
    document.body.innerHTML = `
      <div class="linked-form__field__value"><div class="js-control-phone control-phone">
        <input class="control-phone__formatted" id="num" value="+998 90-123-4567"></div>
        <div class="js-tip-holder"><div class="tips js-tip card-cf-actions-tip" id="tips" hidden>
          <div class="tips-item js-tips-item js-cf-actions-item" data-type="phone" data-widget="utel" id="utel">UTel</div>
          <div class="tips-item js-tips-item js-cf-actions-item" data-type="phone" data-widget="onpbx" id="pbx">onlinePBX</div>
          <div class="tips-item js-tips-item js-cf-actions-item" data-type="write_first" id="tg">Telegram</div>
          <div class="tips-item js-tips-item js-cf-actions-item" data-type="copy" id="copy">Копировать</div>
          <div class="tips-item makeroi-tip" id="sms">SMS ESKIZ.UZ - Отправить смс</div>
        </div></div></div>`;
    const pressed: string[] = [];
    document.getElementById("num")!.addEventListener("click", () => document.getElementById("tips")!.removeAttribute("hidden"));
    for (const id of ["utel", "pbx", "tg", "copy", "sms"])
      document.getElementById(id)!.addEventListener("click", () => pressed.push(id));
    expect(await pressCall(document, "+998901234567", 500, "UTeL")).toBe("tips");
    expect(pressed).toEqual(["utel"]);
    expect(findCallItem(document, "onlinePBX")?.id).toBe("pbx");
    expect(findCallItem(document, "")?.id).toBe("utel");
  });

  it("does not press UTeL for a user with no UTeL line, and says so", async () => {
    document.body.innerHTML = `
      <input class="control-phone__formatted" id="num" value="+998 90-123-4567">
      <div class="tips"><div class="tips-item" data-type="phone" data-widget="utel" id="utel">UTel</div></div>`;
    let pressed = false;
    document.getElementById("utel")!.addEventListener("click", () => (pressed = true));
    const w = window as unknown as { __AMO_UTEL_WIDGET_INFO__?: unknown };
    w.__AMO_UTEL_WIDGET_INFO__ = { widget_enable: false, sip_user: { attached: null } };
    try {
      expect(await pressCall(document, "+998901234567", 300)).toBe("no_line");
      expect(pressed).toBe(false);
      w.__AMO_UTEL_WIDGET_INFO__ = { widget_enable: true, sip_user: { attached: true, credential: {} } };
      expect(await pressCall(document, "+998901234567", 300)).toBe("tips");
      expect(pressed).toBe(true);
    } finally {
      delete w.__AMO_UTEL_WIDGET_INFO__;
    }
  });

  it("never presses copy, edit, Telegram or SMS when no phone system is there", () => {
    document.body.innerHTML = `<div class="tips">
      <div class="tips-item" data-type="copy">Копировать</div>
      <div class="tips-item" data-type="write_first">Telegram</div>
      <div class="tips-item makeroi-tip">SMS - Отправить смс</div></div>`;
    expect(findCallItem(document)).toBeNull();
  });

  it("clicks the number again when amoCRM had not wired it up yet", async () => {
    // Live on najotnur01 (2026-12-22): the number is drawn before its click works.
    document.body.innerHTML = `<input class="control-phone__formatted" id="num" value="+998 90-123-4567">`;
    let clicks = 0;
    const pressed: string[] = [];
    document.getElementById("num")!.addEventListener("click", () => {
      clicks += 1;
      if (clicks < 3) return; // the first two clicks come too early
      const tips = document.createElement("div");
      tips.className = "tips";
      tips.innerHTML = `<div class="tips-item" data-type="phone" data-widget="utel" id="utel">UTel</div>`;
      document.body.appendChild(tips);
      document.getElementById("utel")!.addEventListener("click", () => pressed.push("utel"));
    });
    expect(await pressCall(document, "+998901234567", 200, "UTeL")).toBe("tips");
    expect(clicks).toBe(3);
    expect(pressed).toEqual(["utel"]);
  });

  it("closes a list that opened without the call item and opens it again", async () => {
    document.body.innerHTML = `<input class="control-phone__formatted" id="num" value="+998 90-123-4567">
      <div class="tips" id="tips" hidden></div>`;
    const tips = document.getElementById("tips")!;
    let opens = 0;
    const pressed: string[] = [];
    document.getElementById("num")!.addEventListener("click", (e) => {
      e.stopPropagation();
      opens += 1;
      // first open: the phone system has not added its item yet
      tips.innerHTML =
        opens === 1
          ? `<div class="tips-item" data-type="copy">Копировать</div>`
          : `<div class="tips-item" data-type="phone" data-widget="utel" id="utel">UTel</div>`;
      tips.removeAttribute("hidden");
      document.getElementById("utel")?.addEventListener("click", () => pressed.push("utel"));
    });
    document.body.addEventListener("click", (e) => {
      if (e.target === document.body) tips.setAttribute("hidden", "");
    });
    expect(await pressCall(document, "+998901234567", 200, "UTeL")).toBe("tips");
    expect(opens).toBe(2);
    expect(pressed).toEqual(["utel"]);
  });

  it("gives up after a few clicks and asks the manager", async () => {
    document.body.innerHTML = `<input class="control-phone__formatted" id="num" value="+998 90-123-4567">`;
    let clicks = 0;
    document.getElementById("num")!.addEventListener("click", () => (clicks += 1));
    expect(await pressCall(document, "+998901234567", 100)).toBe("manual");
    expect(clicks).toBe(5);
  });

  it("uses a tel: link when no call item opens", async () => {
    document.body.innerHTML = `<a href="tel:+998901234567" id="tel">+998 90 123 45 67</a>`;
    let clicks = 0;
    document.getElementById("tel")!.addEventListener("click", (e) => {
      e.preventDefault();
      clicks += 1;
    });
    expect(await pressCall(document, "998901234567", 300)).toBe("tel");
    expect(clicks).toBeGreaterThan(0);
  });

  it("asks the manager to click when the number is not on the page", async () => {
    expect(await pressCall(document, "998901234567", 200)).toBe("manual");
  });

  it("knows which lead card is open", () => {
    const win = { location: { pathname: "/leads/detail/77", search: "" } } as unknown as Window;
    expect(onLeadCard(77, win)).toBe(true);
    expect(onLeadCard(7, win)).toBe(false);
  });
});
