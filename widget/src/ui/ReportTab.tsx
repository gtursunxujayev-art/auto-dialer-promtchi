import { useEffect, useState } from "preact/hooks";
import type { Api, Meta, Report } from "../lib/api";
import { t } from "../lib/i18n";

// The head of sales' report: per rep, per rule and per day, for today, 7 or 30 days.

export const PERIODS = [1, 7, 30] as const;

function name(meta: Meta, id: number | null): string {
  if (!id) return "—";
  return meta.users.find((u) => u.id === id)?.name ?? `#${id}`;
}

export function ReportTab({ api, meta }: { api: Api; meta: Meta }) {
  const [days, setDays] = useState<number>(7);
  const [report, setReport] = useState<Report | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    setReport(null);
    setFailed(false);
    api.report(days).then(setReport, () => setFailed(true));
  }, [days]);
  const usesAccept = !!report?.reps.some((r) => r.offers > 0);
  return (
    <div class="ld-stack" data-tab-body="report">
      <div class="ld-tabs ld-tabs--small" role="group">
        {PERIODS.map((d) => (
          <button key={d} type="button" class={`ld-tab${d === days ? " ld-tab--on" : ""}`} data-period={d} onClick={() => setDays(d)}>
            {t(d === 1 ? "report.today" : "report.days", { n: d })}
          </button>
        ))}
      </div>
      {failed && <p class="ld-error">{t("common.error")}</p>}
      {!report && !failed && <p class="ld-muted">{t("common.loading")}</p>}
      {report && (
        <>
          <p data-totals>
            {t("report.totals", {
              assigned: report.totals.assigned,
              skipped: report.totals.skipped,
              failed: report.totals.failed,
              waiting: report.totals.waiting,
            })}
          </p>
          {report.reps.length === 0 ? (
            <p class="ld-empty">{t("stats.empty")}</p>
          ) : (
            <table class="ld-table" data-table="reps">
              <thead>
                <tr>
                  <th>{t("stats.manager")}</th>
                  <th>{t("report.assigned")}</th>
                  <th>{t("report.share")}</th>
                  <th>{t("report.client_owner")}</th>
                  {usesAccept && <th>{t("report.accepted")}</th>}
                  {usesAccept && <th>{t("report.missed")}</th>}
                  {usesAccept && <th>{t("report.declined")}</th>}
                  {usesAccept && <th>{t("report.avg_accept")}</th>}
                </tr>
              </thead>
              <tbody>
                {report.reps.map((r) => (
                  <tr key={r.user_id} data-user={r.user_id}>
                    <td>{name(meta, r.user_id)}</td>
                    <td>{r.assigned}</td>
                    <td>{Math.round(r.share * 100)}%</td>
                    <td>{r.client_owner}</td>
                    {usesAccept && <td>{r.accepted}</td>}
                    {usesAccept && <td>{r.missed}</td>}
                    {usesAccept && <td>{r.declined}</td>}
                    {usesAccept && <td>{r.avg_accept_seconds === null ? "—" : t("report.seconds", { n: r.avg_accept_seconds })}</td>}
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {report.rules.length > 0 && (
            <table class="ld-table" data-table="rules">
              <thead>
                <tr>
                  <th>{t("log.rule")}</th>
                  <th>{t("report.assigned")}</th>
                  <th>{t("report.skipped")}</th>
                  <th>{t("report.failed")}</th>
                </tr>
              </thead>
              <tbody>
                {report.rules.map((r) => (
                  <tr key={String(r.rule_id)}>
                    <td>{r.rule_name ?? "—"}</td>
                    <td>{r.assigned}</td>
                    <td>{r.skipped}</td>
                    <td>{r.failed}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {report.per_day.length > 1 && (
            <table class="ld-table" data-table="days">
              <thead>
                <tr>
                  <th>{t("report.day")}</th>
                  <th>{t("report.assigned")}</th>
                </tr>
              </thead>
              <tbody>
                {report.per_day.map((d) => (
                  <tr key={d.date}>
                    <td>{d.date.split("-").reverse().join(".")}</td>
                    <td>{d.assigned}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          <p class="ld-hint">{t("report.hint", { tz: report.timezone })}</p>
        </>
      )}
    </div>
  );
}
