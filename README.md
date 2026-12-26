![CI](https://github.com/rTIRTH/Link-Shortener/actions/workflows/ci.yml/badge.svg)

# Link Shortener

A multi-user URL shortener. Every account gets its own namespace, so
`/alice/portfolio` and `/bob/portfolio` can both exist.

**Live site:** https://link-shortener-tcom.onrender.com

**Stack:** Python 3.12, FastAPI, SQLAlchemy 2, Alembic, PostgreSQL (SQLite for local runs),
Redis (optional), Jinja2 templates with plain JavaScript, Gunicorn, Docker, pytest,
GitHub Actions, Render.

## Features

**Links**
- Short links with random base62 codes or custom aliases, unique per user (`/username/alias`).
  Changing your username keeps your old links working.
- Schedule (start and end time), password-protected links, click limit, tags, archive,
  duplicate, and a preview page that shows the destination before redirecting.
- UTM builder for campaign links, and a history of every destination change.
- Link check when a link is made or changed: only http/https, no localhost or private
  addresses, an optional blocklist, and an optional Google Safe Browsing key.
- Redis cache for redirects (a cache hit needs no database query) and rate limiting. The site
  also works without Redis (it just skips caching and rate limiting).

**Analytics**
- Per link: bar, line and area charts by day and by hour, devices, referrers, and an audience
  section (country, city, unique visitors, busiest times). A visitor is counted from a salted
  hash, so no IP address is ever stored.
- Compare several links in one graph.
- Activity log of every change of a link (created, went live, switched on or off, click limit
  reached, destination changed). The latest 10 show first; older ones sit behind a
  **Show earlier changes** button.

**Import, export and bulk work**
- CSV export (with spreadsheet-formula-injection protection) and CSV import.
- Select many links to delete, archive, tag, download QR codes, or edit together on one
  Bulk page (up to 200 links).
- QR code per link with its own colours and style, and a zip of many QR codes.

**Unshorten**
- Paste any short link and see where it really goes, step by step, without opening the page.
  Redirects are followed safely (no private networks, a few steps, a time limit, HEAD
  requests first). Links made on this site are read from the database, so no click is
  counted and a password-protected link never gives its destination away. Each person has an
  hourly limit.

**Accounts**
- Sign up with an emailed code (when email is set up), log in, forgot password (a signed,
  one-hour, single-use link), change email, profile photo with an in-browser cropper
  (re-encoded on the server), and delete account. Passwords use bcrypt; sessions are signed
  cookies.
- Email alerts per link: click limit reached, reached N clicks, or ends within a day.

**Languages and looks**
- English, Hindi and Gujarati, with the languages' own digits.
- Light, dark or system mode, and five colour schemes: Default, Classic, Neon, Glass Aurora
  and Soft Clay.
- A built-in Guide page with search.

**Install as an app**
- An installable web app (manifest, icons, a small offline page). On phones a slim
  **Get the app** bar offers the install; logged-in people also find it in the avatar menu;
  computers show a QR code on the start page. It works with Chrome and Edge's own install
  box, and shows the steps on iPhone.

**Plans (later)**
- Every feature is free for now. `app/features.py` is a gate, so a feature can be moved to a
  paid plan by adding its name to `PAID`.

## Run locally (no Docker)
```bash
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env              # optional
alembic upgrade head              # creates the SQLite database
uvicorn app.main:create_app --factory --reload
```
Open http://127.0.0.1:8000

## Run with Docker (app + PostgreSQL + Redis)
```bash
docker compose up --build
```
Open http://localhost:8000

## Settings (environment variables)
Only `SECRET_KEY` and `DATABASE_URL` matter online; everything else has a default. See
`.env.example` for notes on each.

| Variable | Default | What it does |
| --- | --- | --- |
| `SECRET_KEY` | dev value | Signs sessions and emailed links. Use a long random value online. |
| `DATABASE_URL` | SQLite file | The database address (PostgreSQL online). |
| `REDIS_URL` | empty | Optional cache and rate limiting. |
| `BASE_URL` | empty | The public address used in emailed links (Render's own address is used if empty). |
| `HTTPS_ONLY` | `false` | Secure cookies; set `true` online. |
| `CACHE_TTL` | `3600` | Seconds a redirect stays cached. |
| `ADMIN_USERNAMES` | empty | Comma-separated usernames allowed to open `/admin`. |
| `EMAIL_BACKEND` | automatic | `brevo`, `resend`, `console` (development) or `none`. Chosen from the API key if empty. |
| `BREVO_API_KEY`, `RESEND_API_KEY` | empty | Email provider keys (Render's free tier blocks SMTP, so HTTPS APIs are used). |
| `MAIL_FROM`, `MAIL_FROM_NAME` | empty, `Link Shortener` | The sender of emails. |
| `SIGNUP_CODES_PER_DAY` | `200` | Most sign-up code emails per day. |
| `RESET_EMAILS_PER_DAY` | `50` | Most password-reset emails per day. |
| `ALERT_EMAILS_PER_DAY`, `ALERT_EMAILS_PER_USER` | `100`, `10` | Most alert emails per day, in all and for one person. |
| `CRON_SECRET` | empty | Lets a cron service open `/run-alerts?key=...` (404 without the secret). |
| `GEO_LOOKUP` | `true` | Look up country and city for clicks. |
| `LINK_CHECK`, `LINK_CHECK_TIMEOUT`, `LINK_CHECK_BUDGET` | `true`, `3`, `5` | The check made when a link is saved (seconds). |
| `BLOCKED_DOMAINS` | empty | Comma-separated domains that are always refused (and never opened by Unshorten). |
| `SAFE_BROWSING_API_KEY` | empty | Optional Google Safe Browsing key. |
| `UNSHORTEN_PER_HOUR` | `30` | How many short links one person may unshorten per hour. |

## Tests
```bash
pytest --cov=app
ruff check .
```
The full suite takes a few minutes (bcrypt is slow on purpose). The tests also enforce some
rules for contributors:
- Every user-visible string goes through the translation helpers and needs Hindi and Gujarati
  text in `app/locales/`. Unused translations fail too.
- Colours come only from CSS variables, and colour schemes may only set variables.
- A new feature needs a gate entry in `app/features.py`, a locked state, and a Guide card.
- Adding a JavaScript file means listing it in `app/templating.py`.

## Project layout
```
app/
  main.py           application factory: create_app()
  config.py         settings from environment variables
  database.py       engine + session factory
  models.py         users, links, clicks, tags, history and the other tables
  cache.py          Redis cache + rate limiter
  features.py       the paid-plan gate (everything is free for now)
  i18n.py           translations; locales/ holds the Hindi and Gujarati text
  linkcheck.py      the check made when a link is saved
  unshorten.py      follows a short link safely and lists every step
  activity.py, charts.py, insights.py   the activity log, charts and audience numbers
  alerts.py, mailer.py, otp.py, resettoken.py   email alerts, sending, codes, reset links
  importer.py, qr.py, tags.py, utm.py, photos.py, profile.py   the other small helpers
  routers/          auth, dashboard, bulk, redirect, account, admin, language, guide,
                    appearance, tasks, unshorten, pwa   (the "blueprints")
  templates/        HTML pages (Jinja2)
  static/           style.css, small scripts, icons, logo
alembic/            database migrations
tests/              pytest suite
.github/workflows/ci.yml   CI: lint, tests, migrations on Postgres, Docker build
render.yaml         Render blueprint (web service + Redis)
```

## Deploy on Render
1. Push this repo to GitHub.
2. Make a permanent free PostgreSQL database (for example on Neon). Render's own free
   Postgres expires after 30 days, so `render.yaml` does not create one.
3. In Render: **New → Blueprint**, pick the repo. Render reads `render.yaml`, creates the web
   service and Redis, and asks for `DATABASE_URL`: paste the Postgres address.
4. Open the generated `onrender.com` URL once the deploy finishes.

Every start runs `alembic upgrade head`, and Render redeploys on every push. Never delete a
migration file that has already run on the live database.

**Free-tier notes** (check Render's current docs):
- The free web service sleeps after 15 minutes without visitors, and the first visit then
  takes about a minute.
- To keep it awake, a free cron service (for example cron-job.org) can open
  `https://your-app.onrender.com/health` every 10 minutes. Free web services get 750 instance
  hours a month for the whole account, which one always-awake service just fits, so keep it
  the only free web service. A paid instance never sleeps.
