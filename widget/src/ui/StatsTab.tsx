import { useEffect, useState } from "preact/hooks";
import type { Api, Call, Meta, Stats } from "../lib/api";
import { t, type TextKey } from "../lib/i18n";
import { fmtDate, userName } from "../lib/format";

function talk(seconds: number): string {
  const m = Math.floor(seconds / 60);
  const s = seconds % 60;
  return `${m}:${String(s).padStart(2, "0")}`;
}

const RESULT_KEYS: Record<string, TextKey> = {
  answered: "dial.answered",
  no_answer: "dial.result.no_answer",
  busy: "dial.result.busy",
  failed: "dial.result.failed",
  no_phone: "stats.no_phone",
  unknown: "dial.result.unknown",
  pending: "dial.calling",
};

/** Each manager sees their own numbers; an admin sees everyone's, or one manager's. */
export function StatsTab({ api, meta }: { api: Api; meta: Meta }) {
  const [days, setDays] = useState(1);
  const [userId, setUserId] = useState(0);
  const [stats, setStats] = useState<Stats | null>(null);
  const [calls, setCalls] = useState<Call[]>([]);
  const [error, setError] = useState(false);

  useEffect(() => {
    setError(false);
    api.stats(days, userId || undefined).then(setStats, () => setError(true));
  }, [days, userId]);
  useEffect(() => {
    api.calls(50).then(setCalls, () => undefined);
  }, []);

  const host = `https://${location.host}`;
  return (
    <div class="ld-stack" data-tab-body="stats">
      <div class="ld-row ld-filters">
        <div class="ld-lang" role="group" aria-label={t("stats.period")}>
          {([1, 7, 30] as const).map((d) => (
            <button
              key={d}
              type="button"
              class={`ld-lang__btn${days === d ? " ld-lang__btn--on" : ""}`}
              data-days={d}
              onClick={() => setDays(d)}
            >
              {t(d === 1 ? "stats.today" : d === 7 ? "stats.days7" : "stats.days30")}
            </button>
          ))}
        </div>
        {meta.is_admin ? (
          <select class="ld-input ld-input--short" value={String(userId)} onChange={(e) => setUserId(Number((e.target as HTMLSelectElement).value))}>
            <option value="0">{t("stats.everyone")}</option>
            {meta.users.map((u) => (
              <option key={u.id} value={String(u.id)}>
                {u.name}
              </option>
            ))}
          </select>
        ) : (
          <span class="ld-hint">{t("stats.own_only")}</span>
        )}
      </div>
      {error && <p class="ld-error">{t("common.error")}</p>}
      {stats && !stats.users.length && <div class="ld-empty">{t("stats.empty")}</div>}
      {stats && stats.users.length > 0 && (
        <table class="ld-table" data-stats>
          <thead>
            <tr>
              <th>{t("stats.user")}</th>
              <th>{t("stats.runs")}</th>
              <th>{t("stats.minutes")}</th>
              <th>{t("stats.calls")}</th>
              <th>{t("stats.answered")}</th>
              <th>{t("stats.not_answered")}</th>
              <th>{t("stats.talk")}</th>
              <th>{t("stats.given_up")}</th>
              <th>{t("stats.no_phone")}</th>
            </tr>
          </thead>
          <tbody>
            {stats.users.map((u) => (
              <tr key={u.user_id} data-user={u.user_id}>
                <td>{userName(meta, u.user_id)}</td>
                <td>{u.runs}</td>
                <td>{u.minutes}</td>
                <td>{u.calls}</td>
                <td>
                  {u.answered}
                  {u.calls ? <span class="ld-muted"> ({Math.round((100 * u.answered) / u.calls)}%)</span> : null}
                </td>
                <td>{u.not_answered}</td>
                <td>{talk(u.talk_s)}</td>
                <td>{u.given_up}</td>
                <td>{u.no_phone}</td>
              </tr>
            ))}
            {stats.users.length > 1 && (
              <tr class="ld-total" data-total>
                <td>{t("stats.total")}</td>
                <td>{stats.total.runs}</td>
                <td>{stats.total.minutes}</td>
                <td>{stats.total.calls}</td>
                <td>{stats.total.answered}</td>
                <td>{stats.total.not_answered}</td>
                <td>{talk(stats.total.talk_s)}</td>
                <td>{stats.total.given_up}</td>
                <td />
              </tr>
            )}
          </tbody>
        </table>
      )}
      {calls.length > 0 && (
        <>
          <h3 class="ld-h3">{t("stats.recent")}</h3>
          <table class="ld-table" data-calls>
            <thead>
              <tr>
                <th>{t("stats.time")}</th>
                <th>{t("stats.lead")}</th>
                <th>{t("stats.user")}</th>
                <th>{t("stats.result")}</th>
                <th>{t("stats.talk")}</th>
              </tr>
            </thead>
            <tbody>
              {calls.map((c) => (
                <tr key={c.id}>
                  <td>{fmtDate(c.started_at)}</td>
                  <td>
                    <a href={`${host}/leads/detail/${c.lead_id}`} target="_blank" rel="noopener">
                      #{c.lead_id}
                    </a>
                    {c.phone_tail ? <span class="ld-muted"> ···{c.phone_tail}</span> : null}
                  </td>
                  <td>{userName(meta, c.user_id ?? null)}</td>
                  <td>
                    <span class={`ld-status ld-status--${c.result}`}>{t(RESULT_KEYS[c.result] ?? "dial.result.unknown")}</span>
                  </td>
                  <td>{c.result === "answered" ? talk(c.duration_s) : ""}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </div>
  );
}
