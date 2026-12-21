# Lid taqsimlash: lead distribution for amoCRM

A promtchi widget that gives new and moved deals to managers automatically. It has a FastAPI
backend (`backend/`), an amoCRM widget (`widget/`) and deploy files (`deploy/`, `Dockerfile`,
`railway.json`). The layout follows `dublicate-control`. One deployment serves many amoCRM accounts,
connected in either of two ways: the public amoМаркет integration (OAuth 2.0), or a private
integration the client makes in their own account (keys typed into the widget, see below). Every
rule, queue item, log line and subscription belongs to one account (one tenant).

## What it does

- **Rules.** Each rule names a pipeline (voronka), one or more stages (bosqiç) and when it fires:
  when a deal is created there, when a deal is moved there, or both. If several rules match, the
  one higher in the list wins (the order is changed with the arrows).
- **Round robin** (`round_robin`): one manager after another. The queue position is kept per rule
  under a row lock, so two deals never get the same turn.
- **By workload** (`workload`): the manager with the fewest open deals (every stage but won/lost)
  in this pipeline or in all pipelines; a tie goes to the next one in the queue. Counts are read
  from amoCRM (up to 5,000 deals), kept for two minutes and bumped after every assignment.
- **Contacts and company** of the deal get the same responsible manager (each can be turned off).
- **Follow-up task** for the new manager (type, deadline in minutes, text) and a **note** on the
  deal. Texts take `{manager}`, `{lead_name}`, `{lead_id}` and `{rule}`.
- Optional: leave the deal alone when its responsible is already one of the rule's managers.
  Inactive amoCRM users are dropped from every queue.
- **Log** (every assignment, skip and failure) and **stats** (deals per manager today / 7 days).
- UI in Uzbek (new Latin alphabet) and Russian, switched in the widget header.

## How it works

1. On start the backend reads the account (`/api/v4/account`, users, pipelines, task types), stores
   it, and registers its amoCRM webhook (`add_lead`, `status_lead`) at
   `${PUBLIC_BASE_URL}/hooks/amocrm/<key>`, where the key is derived from the integration secret
   (amoCRM does not sign webhooks, so the secret address keeps forged calls out). The meta is
   refreshed every 10 minutes.
2. The webhook only queues the deal (`lead_events`) and answers at once. A burst for the same deal
   and stage is queued once.
3. The worker takes the queue with `SKIP LOCKED`. It reads the deal again and drops the event when
   the deal has moved on, finds the rule, picks the manager (stored on the event, so a retry gives
   the same manager), sets the deal's responsible (retried 5 times with backoff), then the
   contacts, company, task and note (best-effort; problems go to the log).

## Payments (payment.promtchi.uz)

Billing is off until `PAYMENT_WEBHOOK_SECRET` is set; then distribution runs only while the
subscription is paid (`paid_until` in the future) or during the trial (`BILLING_TRIAL_DAYS`,
counted from the account's first install, and only until `BILLING_TRIAL_LEADS` leads were
distributed, default 100, whichever comes first). Unpaid deals are logged as skipped and the widget
shows a banner with a link to the catalog page.

- **Webhook:** set this widget's `webhook_url` in the payment service's `WIDGETS_JSON` to
  `https://<this backend>/hooks/promtchi` with the same `webhook_secret`. The backend checks
  `X-Promtchi-Signature` (`sha256=` HMAC of the raw body), the widget slug
  (`PAYMENT_WIDGET_SLUG`, default `lead-distribution`) and the amoCRM subdomain; events for other
  accounts are acknowledged and ignored.
- **Status API:** every hour (and on start) it reads
  `GET /api/v1/subscriptions/status?widget=<slug>&amo=<subdomain>` with
  `Authorization: Bearer <secret>`, so a missed webhook heals itself.
- **Failed renewal:** the payment service retries a declined card for its grace days (3) and sends
  `access_until`; distribution keeps running until then, and stops after. While the subscription
  is `past_due` or `suspended`, every user sees a notice the first time they open amoCRM in a
  session (`GET /widget/api/notice`, the manifest's `everywhere` location, sessionStorage), until
  the account pays or uninstalls. The widget page shows the same warning.
- **Uninstall and reconnect:** the tenant is registered again with `state` = `uninstalled` or
  `reconnect`. Neither ever cancels (an uninstall may be a mistake): a renewal that falls due
  meanwhile is not charged and the auto-payment is paused with the card kept; a reinstall or
  reconnect charges it at once and carries on. A private integration deleted in amoCRM sends no
  uninstall hook and shows only as `reconnect`: paused the same way.
- **Cancel:** an account admin can turn off the auto-payment in the widget
  (`POST /widget/api/billing/cancel` → the payment service's `POST /api/v1/tenants/cancel`); the
  paid period still runs to its end.
- **Price change:** the `price.changed` event (and the status poll) carries `price_change`
  `{period_months, old_amount_uzs, new_amount_uzs, from}`: the old price is kept until `from`.
  Every user sees it once per browser (the same notice, then localStorage) and on the widget page
  until it starts.
- **Pay links** carry `amo_account_id`: the payment service names an account by its amoCRM id.

## Accounts (OAuth)

- **Install:** amoCRM sends the admin to `GET /oauth/amocrm/callback?code&referer`. The code is
  exchanged at the account's host (only `*.amocrm.ru`, `*.amocrm.com`, `*.kommo.com`), the tokens
  are stored encrypted, then the account's users and pipelines are read and its webhook is
  registered at `/hooks/amocrm/<account id>/<key>` (the key is an HMAC of the account id with the
  client secret, because amoCRM does not sign webhooks).
- **Tokens:** the access token is refreshed a minute before it expires, under a row lock, since
  the refresh token is single-use. A refused refresh marks the account `reconnect` (it must
  install again); an unreachable amoCRM is retried after five minutes.
- **Uninstall:** `GET /oauth/amocrm/uninstall?account_id&client_uuid&signature`, where `signature`
  is the hex HMAC-SHA256 of `client_uuid|account_id` with the client secret. The account is
  switched off and its tokens are wiped; its rules and log stay for a reinstall, and the trial
  still counts from the first install.
- **Widget:** the disposable token names the account; the API shows only that account's data.

## Private integrations

Used to test a new widget version at once (amoМаркет takes days to approve a change) and to sell
the widget without amoМаркет. Nothing goes in environment variables: the keys are stored per
account in the database, encrypted.

1. In the client's amoCRM: Settings → Integrations → Create integration. Redirect URI:
   `https://<backend>/oauth/amocrm/callback`; access to all data; upload the same `widget.zip`.
2. Open the widget's page (advanced settings or the left menu). The backend does not know this
   integration yet, so `/widget/api/*` answers 401 `not_connected` and the widget shows a form:
   integration ID, secret key and a long-lived token (Keys and access tab, up to 5 years), or the
   20-minute authorization code instead.
3. `POST /widget/api/private/connect` checks the keys before storing them: the widget's disposable
   token must be signed with that secret and integration id (this also names the account, host and
   user), the token must read `/api/v4/account` of that account, and the user must be an amoCRM
   admin. The account row gets `connection = private`, the integration id and the encrypted secret.
4. From then on widget tokens of that integration are checked with the stored secret; an
   authorization code's refresh token is refreshed with it. When a long-lived token expires the
   account is marked `reconnect` and the widget asks the admin for a new one ("Update keys" is
   always there for admins).

One amoCRM account is one tenant: switching from public to private (or back) keeps its rules, log
and trial clock, and an uninstall of the connection it no longer uses changes nothing. Without
`AMO_CLIENT_ID`/`AMO_CLIENT_SECRET` the service runs private connections only
(`TOKEN_ENCRYPTION_KEY` is then required).

## Keys that must not move

amoМаркет lets the owner regenerate the client secret. Without these, a new `AMO_CLIENT_SECRET`
would change every account's webhook address (amoCRM's posts get 404) and the derived key the
stored tokens are encrypted with (every account would need reinstalling):

- `STABLE_SECRET`: set it to the client secret the service runs with today (paste the literal
  value, not a reference to `AMO_CLIENT_SECRET`). Webhook keys and the derived token key come from
  it from then on, and a regenerated secret only means updating `AMO_CLIENT_SECRET`.
- `TOKEN_ENCRYPTION_KEY` (a Fernet key, `python -c "from cryptography.fernet import Fernet;
  print(Fernet.generate_key().decode())"`): encrypts new tokens. Older keys still read what they
  wrote (the derived ones automatically, others via `TOKEN_ENCRYPTION_KEY_PREVIOUS`,
  comma-separated), and on every start the service re-encrypts those values with the current key
  (`tokens_reencrypted` in the log). A value no key opens is logged as `token_key_mismatch`.

## Tenants, trial and discounts

Each new public install or private connection is registered with the payment service
(`POST /api/v1/tenants`, Bearer `PAYMENT_WEBHOOK_SECRET`, retried every 10 minutes until it
answers), so the owner sees the tenant and its 7-day trial in the admin panel and can gift months
or give discounts. Discounts come with the hourly status poll (and the `discounts.updated` event)
and the widget shows them, each with a link that pays for exactly that plan length.

## Setup

1. In the technical amoCRM account, amoМаркет → "Мое приложение", create the integration with
   access to leads, contacts, companies, tasks, notes, users and webhooks. Redirect URI:
   `https://<backend>/oauth/amocrm/callback`; uninstall hook: `https://<backend>/oauth/amocrm/uninstall`.
   Copy the integration id and secret key.
2. Railway: create a project with a PostgreSQL service and a service from this repository (it
   builds the `Dockerfile`; `railway.json` sets the health check `/health/live`). Set the variables
   from [.env.example](.env.example); `DATABASE_URL` can be Railway's `${{Postgres.DATABASE_URL}}`.
   Give the service a public domain and put it in `PUBLIC_BASE_URL`.
3. Migrations run on every start (`alembic upgrade head`). `/health` shows how many accounts are
   active, need a reinstall, or uninstalled.
4. Build the widget with the backend address and upload `widget/widget.zip` in the integration's
   settings:

   ```bash
   cd widget && npm ci && LEAD_API_BASE=https://<backend> NODE_ENV=production npm run build
   ```

   `LEAD_LEFT_MENU=0` leaves out the left-menu item. The rules page opens from the widget's
   advanced settings or from "Taqsimlaş / Распределение" in the left menu.
5. An amoCRM admin of each account creates the rules there. Other users can see rules, log and
   stats.

Without Railway: `docker compose --env-file .env -f deploy/docker-compose.yml up -d --build`
(PostgreSQL 16, the backend and Caddy for https on `PUBLIC_DOMAIN`).

## Development

```bash
cd backend && pip install -e ".[dev]"
ruff check . && ruff format --check . && mypy src
TEST_DATABASE_URL=postgresql+asyncpg://lid:lid@127.0.0.1:5432/lid_test pytest

cd widget && npm ci && npm test && npm run build
```

Tests need a PostgreSQL database (CI starts one). amoCRM is faked in `backend/tests/fake_amo.py`.
