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
