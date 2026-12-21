import { useEffect, useState } from "preact/hooks";
import type { Meta, Rule, RuleBody, RuleQuality } from "../lib/api";
import { t, type TextKey } from "../lib/i18n";
import { conditionComplete, Conditions } from "./Conditions";

export function defaultRule(meta: Meta): RuleBody {
  const pipeline = meta.pipelines[0];
  const firstOpen = pipeline?.statuses.find((s) => !s.closed);
  return {
    name: t("rule.name_default"),
    enabled: true,
    pipeline_id: pipeline?.id ?? 0,
    status_ids: firstOpen ? [firstOpen.id] : [],
    on_create: true,
    on_move: true,
    mode: "round_robin",
    member_ids: [],
    workload_scope: "pipeline",
    skip_if_member: false,
    skip_idle: false,
    idle_minutes: 60,
    reassign_contacts: true,
    reassign_companies: true,
    task_enabled: false,
    task_text: t("rule.task_text_default"),
    task_type_id: meta.task_types[0]?.id ?? 1,
    task_due_minutes: 60,
    note_enabled: false,
    note_text: t("rule.note_text_default"),
    only_online: false,
    accept_mode: "off",
    accept_seconds: 60,
    accept_rounds: 3,
    accept_fallback: "queue",
    accept_fallback_user_id: null,
    use_schedule: false,
    max_open_leads: null,
    max_open_tasks: null,
    active_days: [],
    active_from: null,
    active_to: null,
    shares: {},
    reset_days: null,
    owner_first: false,
    conditions: [],
    move_pipeline_id: null,
    move_status_id: null,
  };
}

/** A number box where empty means "none". */
function optionalNumber(value: string, min: number, max: number): number | null {
  if (value.trim() === "") return null;
  const n = Math.round(Number(value));
  return Number.isFinite(n) ? Math.min(max, Math.max(min, n)) : null;
}

export function bodyOf(rule: Rule): RuleBody {
  const { id: _id, position: _p, last_user_id: _l, next_user_id: _n, ...body } = rule;
  return body;
}

/** The first problem of a rule body, as a text key, or null when it can be saved. */
export function validate(body: RuleBody): TextKey | null {
  if (!body.name.trim()) return "rule.errors.name";
  if (!body.status_ids.length) return "rule.errors.stages";
  if (!body.on_create && !body.on_move) return "rule.errors.when";
  if (!body.member_ids.length) return "rule.errors.managers";
  if (body.accept_mode !== "off" && body.accept_fallback === "user" && !body.accept_fallback_user_id)
    return "rule.errors.fallback_user";
  if (body.mode === "share" && !body.member_ids.some((id) => (body.shares[String(id)] ?? 0) > 0)) return "rule.errors.shares";
  if (!!body.active_from !== !!body.active_to) return "rule.errors.hours";
  if (!body.conditions.every(conditionComplete)) return "rule.errors.conditions";
  if (body.move_pipeline_id === body.pipeline_id && body.move_status_id !== null && body.status_ids.includes(body.move_status_id))
    return "rule.errors.move";
  return null;
}

function toggle(list: number[], id: number, on: boolean): number[] {
  return on ? (list.includes(id) ? list : [...list, id]) : list.filter((x) => x !== id);
}

interface Props {
  meta: Meta;
  initial: RuleBody;
  isNew: boolean;
  onSave: (body: RuleBody) => Promise<void>;
  onCancel: () => void;
  /** The saved rule's quality view (an existing rule only). */
  loadQuality?: () => Promise<RuleQuality>;
}

/** What the "by work quality" mode sees: each rep's week of work, score and share. */
export function QualityTable({ meta, load }: { meta: Meta; load: () => Promise<RuleQuality> }) {
  const [data, setData] = useState<RuleQuality | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    load().then(setData, () => setFailed(true));
  }, []);
  if (failed || (data && !data.known)) return <p class="ld-hint" data-quality="unknown">{t("quality.unknown")}</p>;
  if (!data) return <p class="ld-muted">{t("common.loading")}</p>;
  const total = data.reps.reduce((sum, r) => sum + r.weight, 0) || 1;
  const name = (id: number) => meta.users.find((u) => u.id === id)?.name ?? `#${id}`;
  const reps = [...data.reps].sort((a, b) => b.weight - a.weight);
  return (
    <div class="ld-quality" data-quality="known">
      <p class="ld-label">{t("quality.title", { days: String(data.window_days) })}</p>
      <table class="ld-table">
        <thead>
          <tr>
            <th>{t("stats.manager")}</th>
            <th>{t("quality.calls")}</th>
            <th>{t("quality.talk")}</th>
            <th>{t("quality.tasks")}</th>
            <th>{t("quality.overdue")}</th>
            <th>{t("quality.fast")}</th>
            <th>{t("quality.score")}</th>
            <th>{t("quality.share")}</th>
            <th>{t("quality.given")}</th>
          </tr>
        </thead>
        <tbody>
          {reps.map((r) => (
            <tr key={r.user_id} data-user={r.user_id}>
              <td>{name(r.user_id)}</td>
              <td>{r.calls}</td>
              <td>{r.talk_minutes}</td>
              <td>{r.tasks_done}</td>
              <td>{r.overdue}</td>
              <td>{r.fast_share === null ? "—" : `${Math.round(r.fast_share * 100)}%`}</td>
              <td>{r.score}</td>
              <td>{Math.round((r.weight / total) * 100)}%</td>
              <td>{r.given_24h}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p class="ld-hint">{t("quality.formula")}</p>
    </div>
  );
}

export function RuleEditor({ meta, initial, isNew, onSave, onCancel, loadQuality }: Props) {
  const [body, setBody] = useState<RuleBody>(initial);
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const set = <K extends keyof RuleBody>(key: K, value: RuleBody[K]) => setBody((b) => ({ ...b, [key]: value }));
  const pipeline = meta.pipelines.find((p) => p.id === body.pipeline_id);
  const users = meta.users.filter((u) => u.active || body.member_ids.includes(u.id));

  async function submit(e: Event) {
    e.preventDefault();
    const problem = validate(body);
    if (problem) return setError(t(problem));
    setSaving(true);
    setError(null);
    try {
      await onSave(body);
    } catch {
      setError(t("common.error"));
    } finally {
      setSaving(false);
    }
  }

  return (
    <form class="ld-card ld-editor" onSubmit={submit}>
      <h3 class="ld-h3">{t(isNew ? "rule.title_new" : "rule.title_edit")}</h3>

      <label class="ld-field">
        <span class="ld-label">{t("rule.name")}</span>
        <input
          class="ld-input"
          name="name"
          value={body.name}
          maxLength={200}
          onInput={(e) => set("name", (e.target as HTMLInputElement).value)}
        />
      </label>

      <label class="ld-field">
        <span class="ld-label">{t("rule.pipeline")}</span>
        <select
          class="ld-input"
          name="pipeline"
          value={String(body.pipeline_id)}
          onChange={(e) => {
            const id = Number((e.target as HTMLSelectElement).value);
            const first = meta.pipelines.find((p) => p.id === id)?.statuses.find((s) => !s.closed);
            setBody((b) => ({ ...b, pipeline_id: id, status_ids: first ? [first.id] : [] }));
          }}
        >
          {meta.pipelines.map((p) => (
            <option key={p.id} value={String(p.id)}>
              {p.name}
            </option>
          ))}
        </select>
      </label>

      <fieldset class="ld-field">
        <legend class="ld-label">{t("rule.stages")}</legend>
        <p class="ld-hint">{t("rule.stages_hint")}</p>
        <div class="ld-chips">
          {(pipeline?.statuses ?? [])
            .filter((s) => !s.closed)
            .map((s) => (
              <label key={s.id} class="ld-check" style={s.color ? { borderLeftColor: s.color } : undefined}>
                <input
                  type="checkbox"
                  data-status={s.id}
                  checked={body.status_ids.includes(s.id)}
                  onChange={(e) => set("status_ids", toggle(body.status_ids, s.id, (e.target as HTMLInputElement).checked))}
                />
                {s.name}
              </label>
            ))}
        </div>
      </fieldset>

      <fieldset class="ld-field">
        <legend class="ld-label">{t("rule.when")}</legend>
        <label class="ld-check">
          <input type="checkbox" name="on_create" checked={body.on_create} onChange={(e) => set("on_create", (e.target as HTMLInputElement).checked)} />
          {t("rule.on_create")}
        </label>
        <label class="ld-check">
          <input type="checkbox" name="on_move" checked={body.on_move} onChange={(e) => set("on_move", (e.target as HTMLInputElement).checked)} />
          {t("rule.on_move")}
        </label>
      </fieldset>

      <fieldset class="ld-field">
        <legend class="ld-label">{t("rule.conditions")}</legend>
        <p class="ld-hint">{t("rule.conditions_hint")}</p>
        <Conditions meta={meta} value={body.conditions} onChange={(next) => set("conditions", next)} />
      </fieldset>

      <fieldset class="ld-field">
        <legend class="ld-label">{t("rule.mode")}</legend>
        {(["round_robin", "workload", "quality", "share"] as const).map((mode) => (
          <label key={mode} class="ld-radio">
            <input type="radio" name="mode" value={mode} checked={body.mode === mode} onChange={() => set("mode", mode)} />
            <span>
              <b>{t(`rule.mode.${mode}` as TextKey)}</b>
              <span class="ld-hint">{t(`rule.mode.${mode}_hint` as TextKey)}</span>
            </span>
          </label>
        ))}
        {body.mode === "workload" && (
          <label class="ld-field ld-indent">
            <span class="ld-label">{t("rule.scope")}</span>
            <select
              class="ld-input"
              name="scope"
              value={body.workload_scope}
              onChange={(e) => set("workload_scope", (e.target as HTMLSelectElement).value as RuleBody["workload_scope"])}
            >
              <option value="pipeline">{t("rule.scope.pipeline")}</option>
              <option value="all">{t("rule.scope.all")}</option>
            </select>
          </label>
        )}
        {body.mode === "quality" && (
          <div class="ld-indent">
            {loadQuality && initial.mode === "quality" ? (
              <QualityTable meta={meta} load={loadQuality} />
            ) : (
              <p class="ld-hint">{t("quality.save_first")}</p>
            )}
          </div>
        )}
      </fieldset>

      {body.mode === "share" && (
        <fieldset class="ld-field ld-indent" data-section="shares">
          <legend class="ld-label">{t("rule.shares")}</legend>
          {body.member_ids.length === 0 && <p class="ld-hint">{t("rule.shares_pick")}</p>}
          {body.member_ids.map((id) => (
            <label key={id} class="ld-row ld-share">
              <span>{meta.users.find((u) => u.id === id)?.name ?? `#${id}`}</span>
              <input
                class="ld-input ld-input--num"
                type="number"
                min={0}
                max={100}
                data-share={id}
                value={body.shares[String(id)] ?? 0}
                onInput={(e) => set("shares", { ...body.shares, [String(id)]: optionalNumber((e.target as HTMLInputElement).value, 0, 100) ?? 0 })}
              />
              %
            </label>
          ))}
          <p class="ld-hint">
            {t("rule.shares_hint", { total: body.member_ids.reduce((sum, id) => sum + (body.shares[String(id)] ?? 0), 0) })}
          </p>
        </fieldset>
      )}

      <fieldset class="ld-field">
        <legend class="ld-label">{t("rule.managers")}</legend>
        <p class="ld-hint">{t("rule.managers_hint")}</p>
        <div class="ld-chips">
          {users.map((u) => (
            <label key={u.id} class="ld-check">
              <input
                type="checkbox"
                data-user={u.id}
                checked={body.member_ids.includes(u.id)}
                onChange={(e) => set("member_ids", toggle(body.member_ids, u.id, (e.target as HTMLInputElement).checked))}
              />
              {u.name}
            </label>
          ))}
        </div>
        <label class="ld-check">
          <input type="checkbox" name="skip_if_member" checked={body.skip_if_member} onChange={(e) => set("skip_if_member", (e.target as HTMLInputElement).checked)} />
          {t("rule.skip_if_member")}
        </label>
        <label class="ld-check">
          <input type="checkbox" name="owner_first" checked={body.owner_first} onChange={(e) => set("owner_first", (e.target as HTMLInputElement).checked)} />
          {t("rule.owner_first")}
        </label>
        {body.owner_first && <p class="ld-hint">{t("rule.owner_first_hint")}</p>}
        <label class="ld-check">
          <input type="checkbox" name="skip_idle" checked={body.skip_idle} onChange={(e) => set("skip_idle", (e.target as HTMLInputElement).checked)} />
          {t("rule.skip_idle")}
        </label>
        {body.skip_idle && (
          <div>
            <label class="ld-hint">
              {t("rule.idle_minutes")}{" "}
              <input
                type="number"
                name="idle_minutes"
                class="ld-input"
                style={{ width: "90px" }}
                min={5}
                max={1440}
                value={body.idle_minutes}
                onInput={(e) => set("idle_minutes", Number((e.target as HTMLInputElement).value) || 60)}
              />
            </label>
            <p class="ld-hint">{t("rule.skip_idle_hint")}</p>
          </div>
        )}
      </fieldset>

      <fieldset class="ld-field">
        <label class="ld-check">
          <input type="checkbox" name="only_online" checked={body.only_online} onChange={(e) => set("only_online", (e.target as HTMLInputElement).checked)} />
          {t("rule.online")}
        </label>
        {body.only_online && <p class="ld-hint">{t("rule.online_hint")}</p>}
      </fieldset>

      <fieldset class="ld-field" data-section="schedule">
        <label class="ld-check">
          <input type="checkbox" name="use_schedule" checked={body.use_schedule} onChange={(e) => set("use_schedule", (e.target as HTMLInputElement).checked)} />
          {t("rule.use_schedule")}
        </label>
        {body.use_schedule && <p class="ld-hint">{t("rule.use_schedule_hint")}</p>}
      </fieldset>

      <fieldset class="ld-field" data-section="limits">
        <legend class="ld-label">{t("rule.limits")}</legend>
        <div class="ld-row">
          <label class="ld-field">
            <span class="ld-label">{t("rule.max_open_leads")}</span>
            <input
              class="ld-input ld-input--num"
              type="number"
              name="max_open_leads"
              min={1}
              placeholder="—"
              value={body.max_open_leads ?? ""}
              onInput={(e) => set("max_open_leads", optionalNumber((e.target as HTMLInputElement).value, 1, 100000))}
            />
          </label>
          <label class="ld-field">
            <span class="ld-label">{t("rule.max_open_tasks")}</span>
            <input
              class="ld-input ld-input--num"
              type="number"
              name="max_open_tasks"
              min={1}
              placeholder="—"
              value={body.max_open_tasks ?? ""}
              onInput={(e) => set("max_open_tasks", optionalNumber((e.target as HTMLInputElement).value, 1, 100000))}
            />
          </label>
        </div>
        <p class="ld-hint">{t("rule.limits_hint")}</p>
      </fieldset>

      <fieldset class="ld-field" data-section="hours">
        <label class="ld-check ld-label">
          <input
            type="checkbox"
            name="hours_enabled"
            checked={!!body.active_from || body.active_days.length > 0}
            onChange={(e) =>
              setBody((b) =>
                (e.target as HTMLInputElement).checked
                  ? { ...b, active_from: "09:00", active_to: "18:00" }
                  : { ...b, active_from: null, active_to: null, active_days: [] },
              )
            }
          />
          {t("rule.hours")}
        </label>
        {(!!body.active_from || body.active_days.length > 0) && (
          <div class="ld-indent">
            <div class="ld-chips">
              {[1, 2, 3, 4, 5, 6, 7].map((d) => (
                <label key={d} class="ld-check">
                  <input
                    type="checkbox"
                    data-weekday={d}
                    checked={body.active_days.includes(d)}
                    onChange={(e) => set("active_days", toggle(body.active_days, d, (e.target as HTMLInputElement).checked).sort())}
                  />
                  {t(`day.${d}` as TextKey)}
                </label>
              ))}
            </div>
            <div class="ld-row">
              <input class="ld-input ld-input--time" type="time" name="active_from" value={body.active_from ?? ""} onInput={(e) => set("active_from", (e.target as HTMLInputElement).value || null)} />
              –
              <input class="ld-input ld-input--time" type="time" name="active_to" value={body.active_to ?? ""} onInput={(e) => set("active_to", (e.target as HTMLInputElement).value || null)} />
            </div>
            <p class="ld-hint">{t("rule.hours_hint")}</p>
          </div>
        )}
      </fieldset>

      <fieldset class="ld-field" data-section="reset">
        <label class="ld-check">
          <input
            type="checkbox"
            name="reset_enabled"
            checked={body.reset_days !== null}
            onChange={(e) => set("reset_days", (e.target as HTMLInputElement).checked ? 1 : null)}
          />
          {t("rule.reset")}
        </label>
        {body.reset_days !== null && (
          <label class="ld-hint ld-indent">
            {t("rule.reset_days")}{" "}
            <input
              class="ld-input ld-input--num"
              type="number"
              name="reset_days"
              min={1}
              max={365}
              value={body.reset_days}
              onInput={(e) => set("reset_days", optionalNumber((e.target as HTMLInputElement).value, 1, 365) ?? 1)}
            />
          </label>
        )}
      </fieldset>

      <fieldset class="ld-field" data-section="accept">
        <legend class="ld-label">{t("rule.accept")}</legend>
        {(["off", "all", "one"] as const).map((mode) => (
          <label key={mode} class="ld-radio">
            <input type="radio" name="accept_mode" value={mode} checked={body.accept_mode === mode} onChange={() => set("accept_mode", mode)} />
            <span>{t(`rule.accept.${mode}` as TextKey)}</span>
          </label>
        ))}
        {body.accept_mode !== "off" && (
          <div class="ld-indent">
            <p class="ld-hint">{t("rule.accept_hint")}</p>
            <div class="ld-row">
              <label class="ld-field">
                <span class="ld-label">{t("rule.accept_seconds")}</span>
                <input
                  class="ld-input"
                  type="number"
                  name="accept_seconds"
                  min={15}
                  max={1800}
                  value={body.accept_seconds}
                  onInput={(e) => set("accept_seconds", Math.min(1800, Math.max(15, Number((e.target as HTMLInputElement).value) || 60)))}
                />
              </label>
              <label class="ld-field">
                <span class="ld-label">{t(`rule.accept_rounds.${body.accept_mode}` as TextKey)}</span>
                <input
                  class="ld-input"
                  type="number"
                  name="accept_rounds"
                  min={1}
                  max={20}
                  value={body.accept_rounds}
                  onInput={(e) => set("accept_rounds", Math.min(20, Math.max(1, Number((e.target as HTMLInputElement).value) || 1)))}
                />
              </label>
            </div>
            <label class="ld-field">
              <span class="ld-label">{t("rule.accept_fallback")}</span>
              <select
                class="ld-input"
                name="accept_fallback"
                value={body.accept_fallback}
                onChange={(e) => set("accept_fallback", (e.target as HTMLSelectElement).value as RuleBody["accept_fallback"])}
              >
                {(["queue", "user", "keep"] as const).map((v) => (
                  <option key={v} value={v}>
                    {t(`rule.accept_fallback.${v}` as TextKey)}
                  </option>
                ))}
              </select>
            </label>
            {body.accept_fallback === "user" && (
              <select
                class="ld-input"
                name="accept_fallback_user_id"
                value={String(body.accept_fallback_user_id ?? "")}
                onChange={(e) => set("accept_fallback_user_id", Number((e.target as HTMLSelectElement).value) || null)}
              >
                <option value="">—</option>
                {meta.users
                  .filter((u) => u.active)
                  .map((u) => (
                    <option key={u.id} value={String(u.id)}>
                      {u.name}
                    </option>
                  ))}
              </select>
            )}
          </div>
        )}
      </fieldset>

      <fieldset class="ld-field">
        <legend class="ld-label">{t("rule.related")}</legend>
        <label class="ld-check">
          <input type="checkbox" name="reassign_contacts" checked={body.reassign_contacts} onChange={(e) => set("reassign_contacts", (e.target as HTMLInputElement).checked)} />
          {t("rule.reassign_contacts")}
        </label>
        <label class="ld-check">
          <input type="checkbox" name="reassign_companies" checked={body.reassign_companies} onChange={(e) => set("reassign_companies", (e.target as HTMLInputElement).checked)} />
          {t("rule.reassign_companies")}
        </label>
        <label class="ld-field">
          <span class="ld-label">{t("rule.move")}</span>
          <select
            class="ld-input"
            name="move_status"
            value={body.move_status_id ? `${body.move_pipeline_id}:${body.move_status_id}` : ""}
            onChange={(e) => {
              const [p, st] = (e.target as HTMLSelectElement).value.split(":").map(Number);
              setBody((b) => ({ ...b, move_pipeline_id: st ? p : null, move_status_id: st || null }));
            }}
          >
            <option value="">{t("rule.move_none")}</option>
            {meta.pipelines.map((p) =>
              p.statuses
                .filter((st) => p.id !== body.pipeline_id || !body.status_ids.includes(st.id))
                .map((st) => (
                  <option key={`${p.id}:${st.id}`} value={`${p.id}:${st.id}`}>
                    {p.name} → {st.name}
                  </option>
                )),
            )}
          </select>
        </label>
      </fieldset>

      <fieldset class="ld-field">
        <label class="ld-check ld-label">
          <input type="checkbox" name="task_enabled" checked={body.task_enabled} onChange={(e) => set("task_enabled", (e.target as HTMLInputElement).checked)} />
          {t("rule.task")}
        </label>
        {body.task_enabled && (
          <div class="ld-indent">
            <div class="ld-row">
              <label class="ld-field">
                <span class="ld-label">{t("rule.task_type")}</span>
                <select
                  class="ld-input"
                  value={String(body.task_type_id)}
                  onChange={(e) => set("task_type_id", Number((e.target as HTMLSelectElement).value))}
                >
                  {meta.task_types.map((tt) => (
                    <option key={tt.id} value={String(tt.id)}>
                      {tt.name}
                    </option>
                  ))}
                </select>
              </label>
              <label class="ld-field">
                <span class="ld-label">{t("rule.task_due")}</span>
                <input
                  class="ld-input"
                  type="number"
                  min={0}
                  max={43200}
                  value={body.task_due_minutes}
                  onInput={(e) => set("task_due_minutes", Math.max(0, Number((e.target as HTMLInputElement).value) || 0))}
                />
              </label>
            </div>
            <label class="ld-field">
              <span class="ld-label">{t("rule.task_text")}</span>
              <textarea class="ld-input" rows={2} value={body.task_text} onInput={(e) => set("task_text", (e.target as HTMLTextAreaElement).value)} />
            </label>
          </div>
        )}
      </fieldset>

      <fieldset class="ld-field">
        <label class="ld-check ld-label">
          <input type="checkbox" name="note_enabled" checked={body.note_enabled} onChange={(e) => set("note_enabled", (e.target as HTMLInputElement).checked)} />
          {t("rule.note")}
        </label>
        {body.note_enabled && (
          <label class="ld-field ld-indent">
            <span class="ld-label">{t("rule.note_text")}</span>
            <textarea class="ld-input" rows={2} value={body.note_text} onInput={(e) => set("note_text", (e.target as HTMLTextAreaElement).value)} />
          </label>
        )}
        {(body.task_enabled || body.note_enabled) && <p class="ld-hint">{t("rule.placeholders")}</p>}
      </fieldset>

      {error && <p class="ld-error" role="alert">{error}</p>}
      <div class="ld-actions">
        <button type="submit" class="ld-btn ld-btn--primary" disabled={saving}>
          {t("common.save")}
        </button>
        <button type="button" class="ld-btn" onClick={onCancel}>
          {t("common.cancel")}
        </button>
      </div>
    </form>
  );
}
