import { cleanup, render, screen, waitFor } from "@testing-library/preact";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { Meta, RuleQuality } from "../src/lib/api";
import { setLang } from "../src/lib/i18n";
import { QualityTable } from "../src/ui/RuleEditor";

const META = {
  users: [
    { id: 11, name: "Aziz", active: true, is_admin: true },
    { id: 12, name: "Bekzod", active: true, is_admin: false },
  ],
} as unknown as Meta;

const rep = (user_id: number, score: number, weight: number) => ({
  user_id,
  calls: 70,
  talk_minutes: 140,
  tasks_done: 14,
  overdue: 0,
  new_leads: 5,
  fast_share: 0.8,
  score,
  weight,
  given_24h: 3,
});

describe("quality table", () => {
  beforeEach(() => setLang("en"));
  afterEach(cleanup);

  it("shows each rep's score and share, the best first", async () => {
    const data: RuleQuality = { known: true, window_days: 7, reps: [rep(11, 10, 10), rep(12, 30, 30)] };
    const { container } = render(<QualityTable meta={META} load={async () => data} />);
    await waitFor(() => expect(container.querySelector('[data-quality="known"]')).not.toBeNull());
    const rows = container.querySelectorAll("tbody tr");
    expect(rows[0].getAttribute("data-user")).toBe("12");
    expect(rows[0].textContent).toContain("75%");
    expect(rows[1].textContent).toContain("25%");
    expect(rows[0].textContent).toContain("80%");
    expect(screen.getByText("Work in the last 7 days")).toBeTruthy();
  });

  it("says plainly when the data could not be read", async () => {
    const { container } = render(
      <QualityTable meta={META} load={async () => ({ known: false, window_days: 7, reps: [] })} />,
    );
    await waitFor(() => expect(container.querySelector('[data-quality="unknown"]')).not.toBeNull());
  });
});
