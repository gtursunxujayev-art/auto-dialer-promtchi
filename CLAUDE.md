# Project notes for Claude

- Auto-dial (avto qoʻngʻiroq) amoCRM widget for promtchi. Same structure as
  `gtursunxujayev-art/lid-taqsimlash` (it was started from it): FastAPI + SQLAlchemy async +
  Alembic + PostgreSQL backend in `backend/` (package `autodial`), Preact + esbuild widget in
  `widget/`, Railway deploy via the root `Dockerfile` and `railway.json`.
- Works with whatever phone system the client already has in amoCRM (Sipuni, UTeL, ...): the
  widget starts each call through it, as if the manager clicked the number, and the server reads
  the result from the call record the phone system writes (`call_out` note, `call_status`,
  `duration`). Core logic in `autodial/dialing.py`.
- Multi-account (amoМаркет OAuth + private integrations): every table is keyed by `account_id`;
  tokens encrypted in `accounts`; install/uninstall in `autodial/web/oauth.py`. Tenant = amoCRM's
  numeric account id, never the subdomain (renames followed, `autodial/rename.py`).
- Payments: payment.promtchi.uz, widget slug `auto-dial`, signed webhook at `/hooks/promtchi`,
  status API polled hourly. Billing is off without `PAYMENT_WEBHOOK_SECRET`. 7-day trial.
- Calls only inside the account's calling hours (default 9:00 to 18:00: Uzbek law since
  1 November 2026 for advertising calls).
- Uzbek UI text uses the new Latin alphabet (ş ç ö ğ ʼ, no "sh"/"ch"/"oʻ"); the widget test
  `widget/tests/i18n.test.ts` checks it. Russian and English too.
- Tests: `backend` needs PostgreSQL (`TEST_DATABASE_URL`); `widget` runs `npm test`.
  Never commit `.env` or `.env.local`.
