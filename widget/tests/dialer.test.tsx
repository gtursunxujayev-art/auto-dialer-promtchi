import { cleanup, fireEvent, render, screen } from "@testing-library/preact";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Api, Call, NextLead } from "../src/lib/api";
import { Dialer, type Env } from "../src/lib/dialer";
import { setLang } from "../src/lib/i18n";
import { DialerPanel } from "../src/ui/DialerPanel";

const RUN = { id: 5, user_id: 11, stages: [[100, 1001]], scope: "own", paused: false, started_at: "", ended_at: null };
const LEAD: NextLead = {
  lead: { id: 77, name: "Sardor", price: null, pipeline_id: 100, status_id: 1001, responsible_user_id: 11 },
  contact: { id: 5077, name: "Sardor" },
  phones: ["+998901234567"],
  attempt: 1,
  max_attempts: 3,
};

function callOf(result: Call["result"]): Call {
  return {
    id: 9, lead_id: 77, contact_id: 5077, phone_tail: "4567", attempt: 1, started_at: new Date(0).toISOString(),
    finished_at: null, result, result_source: null, duration_s: 0, action: null,
  };
}

/** Timers run only when the test says so. */
function fakeEnv() {
  const timers = new Map<number, { fn: () => void; ms: number }>();
  let id = 0;
  const env: Env = {
    doc: document,
    win: window,
    now: () => 10_000,
    setTimeout: (fn, ms) => {
      timers.set(++id, { fn, ms });
      return id;
    },
    clearTimeout: (key) => void timers.delete(key),
  };
  async function fire(ms: number) {
    for (const [key, timer] of Array.from(timers)) {
      if (timer.ms !== ms) continue;
      timers.delete(key);
      timer.fn();
    }
    await new Promise((done) => setTimeout(done, 0));
    await new Promise((done) => setTimeout(done, 0));
  }
  return { env, fire };
}

function fakeApi(next: unknown[]) {
  const queue = [...next];
  return {
    settings: vi.fn(async () => ({ settings: { ring_seconds: 30 }, can_dial: true })),
    current: vi.fn(async () => ({ session: null, call: null })),
    start: vi.fn(async () => ({ session: RUN })),
    next: vi.fn(async () => queue.shift() ?? { wait: "empty" }),
    startCall: vi.fn(async () => ({ call: callOf("pending") })),
    setHow: vi.fn(async () => ({ ok: true })),
    checkCall: vi.fn(async () => ({ call: callOf("pending") })),
    setResult: vi.fn(async (_id: number, result: Call["result"]) => ({ call: callOf(result) })),
    skip: vi.fn(async () => ({ ok: true })),
    ping: vi.fn(async (_id: number, paused?: boolean) => ({ session: { ...RUN, paused: !!paused } })),
    stop: vi.fn(async () => ({ ok: true })),
  };
}

/** amoCRM's router: "opens" the lead card and shows the phone system's call item on a click. */
function fakeAmo(onCall: () => void) {
  (globalThis as { APP?: unknown }).APP = {
    router: {
      navigate: (url: string) => {
        history.pushState({}, "", url);
        document.body.innerHTML = `<div class="control-phone__formatted" id="num">+998 90 123 45 67</div>`;
        document.getElementById("num")!.addEventListener("click", () => {
          const tips = document.createElement("ul");
          tips.innerHTML = `<li class="tips-item" id="call">Позвонить</li>`;
          document.body.appendChild(tips);
          document.getElementById("call")!.addEventListener("click", onCall);
        });
      },
    },
  };
}

beforeEach(() => {
  setLang("uz");
  localStorage.clear();
  sessionStorage.clear();
  history.pushState({}, "", "/leads/pipeline/100");
});
afterEach(() => {
  cleanup();
  delete (globalThis as { APP?: unknown }).APP;
  document.body.innerHTML = "";
});

describe("Dialer", () => {
  it("takes UTeL's own result when UTeL wrote no record of the call", async () => {
    // Live on najotnur01 (2026-12-22): an unanswered call of 18 s left no record in amoCRM.
    fakeAmo(() => undefined);
    const api = fakeApi([LEAD]);
    const { env, fire } = fakeEnv();
    let now = 10_000;
    env.now = () => now;
    const calls: unknown[] = [];
    (window as unknown as { vue?: unknown }).vue = {
      config: { globalProperties: { $pinia: { _s: new Map([["amoCalls", { calls }]]) } } },
    };
    try {
      const dialer = new Dialer(api as unknown as Api, env);
      await dialer.begin([[100, 1001]], "own");
      await fire(5000);
      expect(api.setResult).not.toHaveBeenCalled(); // UTeL still ringing
      calls.push(
        { direction: "outgoing", number: "998907777777", startTime: new Date(1000), endTime: new Date(3000), talkDuration: 0 },
        { direction: "outgoing", number: "901234567", startTime: new Date(1000), endTime: new Date(19_000), talkDuration: 0 },
      );
      now = 25_000;
      await fire(5000);
      expect(api.setResult).not.toHaveBeenCalled(); // the record may still come
      now = 40_000;
      await fire(5000);
      expect(api.setResult).toHaveBeenCalledWith(9, "no_answer", "uz", "phone", 0);
      expect(dialer.state.phase).toBe("result");
    } finally {
      delete (window as unknown as { vue?: unknown }).vue;
    }
  });

  it("opens the lead, presses the call item and waits for the phone system's record", async () => {
    let rang = 0;
    fakeAmo(() => (rang += 1));
    const api = fakeApi([LEAD]);
    const { env, fire } = fakeEnv();
    const dialer = new Dialer(api as unknown as Api, env);
    await dialer.begin([[100, 1001]], "own");
    expect(location.pathname).toBe("/leads/detail/77");
    expect(rang).toBe(1);
    expect(dialer.state.phase).toBe("calling");
    expect(api.startCall).toHaveBeenCalledWith({ session_id: 5, lead_id: 77, contact_id: 5077, phone: "+998901234567" });
    expect(api.setHow).toHaveBeenCalledWith(9, "tips");
    // The lead being called survives a reload.
    expect(JSON.parse(sessionStorage.getItem("promtchi-autodial-offer")!).offer.lead.id).toBe(77);

    await fire(5000);
    expect(dialer.state.phase).toBe("calling");
    api.checkCall.mockResolvedValueOnce({ call: callOf("answered") });
    await fire(5000);
    expect(dialer.state.phase).toBe("talking");
    expect(dialer.state.done).toEqual({ calls: 1, answered: 1 });
    expect(sessionStorage.getItem("promtchi-autodial-offer")).toBeNull();

    await dialer.next();
    expect(dialer.state.phase).toBe("waiting");
    expect(dialer.state.waiting).toEqual({ wait: "empty" });
    await dialer.stop();
    expect(api.stop).toHaveBeenCalledWith(5);
    expect(dialer.state.phase).toBe("idle");
  });

  it("goes on to the next lead by itself after no answer", async () => {
    fakeAmo(() => undefined);
    const api = fakeApi([LEAD, { ...LEAD, lead: { ...LEAD.lead, id: 78 } }]);
    const { env, fire } = fakeEnv();
    const dialer = new Dialer(api as unknown as Api, env);
    await dialer.begin([[100, 1001]], "own");
    await dialer.tell("no_answer");
    expect(dialer.state.phase).toBe("result");
    await fire(4000);
    expect(api.next).toHaveBeenCalledTimes(2);
    expect(location.pathname).toBe("/leads/detail/78");
    await dialer.stop();
  });

  it("picks up the open call after a page reload", async () => {
    history.pushState({}, "", "/leads/detail/77");
    sessionStorage.setItem("promtchi-autodial-offer", JSON.stringify({ run: 5, offer: LEAD }));
    const api = fakeApi([]);
    api.current.mockResolvedValue({ session: RUN, call: callOf("pending") } as never);
    const { env } = fakeEnv();
    const dialer = new Dialer(api as unknown as Api, env);
    await dialer.resume();
    expect(dialer.state.phase).toBe("calling");
    expect(dialer.state.offer?.lead.id).toBe(77);
    expect(api.next).not.toHaveBeenCalled();
  });

  it("lets only one tab drive the run", async () => {
    localStorage.setItem("promtchi-autodial-tab", JSON.stringify({ id: "other", at: 10_000 }));
    const api = fakeApi([]);
    api.current.mockResolvedValue({ session: RUN, call: null } as never);
    const { env } = fakeEnv();
    const dialer = new Dialer(api as unknown as Api, env);
    await dialer.resume();
    expect(dialer.state.phase).toBe("other_tab");
    expect(api.next).not.toHaveBeenCalled();
  });

  it("pauses without calling the offered lead", async () => {
    const api = fakeApi([]);
    const { env } = fakeEnv();
    const dialer = new Dialer(api as unknown as Api, env);
    api.next.mockResolvedValueOnce({ wait: "retry", next_at: new Date(60_000).toISOString() });
    await dialer.begin([[100, 1001]], "own");
    await dialer.pause(true);
    expect(api.ping).toHaveBeenCalledWith(5, true);
    expect(dialer.state.waiting).toEqual({ wait: "paused" });
  });
});

describe("DialerPanel", () => {
  it("asks the manager how the call ended when the phone button was not found", async () => {
    const api = fakeApi([LEAD]);
    const { env } = fakeEnv();
    const dialer = new Dialer(api as unknown as Api, env);
    // No phone system on the page: the manager clicks the number by hand.
    (globalThis as { APP?: unknown }).APP = { router: { navigate: (url: string) => history.pushState({}, "", url) } };
    const done = dialer.begin([[100, 1001]], "own");
    render(<DialerPanel dialer={dialer} />);
    await done;
    expect(dialer.state.how).toBe("manual");
    expect(await screen.findByText(/kartadagi raqamni özingiz bosing/)).toBeTruthy();
    fireEvent.click(screen.getByText("Javob berdi"));
    await screen.findByText(/Mijoz javob berdi/);
    expect(api.setResult).toHaveBeenCalledWith(9, "answered", "uz");
  }, 15_000);

  it("is hidden when no run is open", () => {
    const { env } = fakeEnv();
    const { container } = render(<DialerPanel dialer={new Dialer(fakeApi([]) as unknown as Api, env)} />);
    expect(container.textContent).toBe("");
  });
});
