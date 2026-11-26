# Common Good

A lending library for Heritage Palms neighbors (Indio, CA). Members list things they're
willing to lend (tools, toys for the grandkids, and more), and other members can ask to borrow them.

## How it works
- **Joining:** members register with their street address, which is geocoded with the
  free US Census geocoder. Addresses within `RADIUS_MILES` (default 1.0) of the clubhouse
  are accepted. Everyone else sees a polite "this is just for Heritage Palms" page.
  To tighten this, list Heritage Palms street names in `config/hp_streets.yaml`.
  Members then confirm their email address.
- **Privacy:** listings never show who owns an item or where it is, and there is no
  "everything this household has" page. An owner's name, address and phone are shown
  only to a borrower whose request they've approved. Photo metadata (including GPS) is removed.
- **Availability:** items that are approved or picked up disappear from search and from
  direct links until the owner marks them returned.
- **Loans:** request (borrower chooses a length, 14 days by default) → owner approves,
  optionally changing the length, or declines → borrower picks up and rates the condition →
  owner marks it returned and rates the condition.
- **Flags:** a member is flagged automatically if a return rating drops 2+ points from the pickup
  rating, if an item comes back at 2/5 or worse, or if a loan is 3+ days overdue. Admins review flags
  on `/admin`. Owners see a borrower's track record ("borrowed 5 times, no problems") before approving.
- **Notifications:** by email, text (Twilio), or both, as each member chooses.
- **Categories:** seeded from `config/categories.yaml` and editable on `/admin/categories`.

## Local development
```sh
uv sync
uv run uvicorn app.main:app --reload     # http://localhost:8000
uv run pytest
```
With no SMTP or Twilio settings, emails and texts are printed to the server log,
including the email-confirmation link you need when you register.

Make yourself an admin after registering:
```sh
uv run python -m app.cli make-admin you@example.com
```

## Deploying to a DigitalOcean droplet
1. Create an Ubuntu droplet and install Docker (`curl -fsSL https://get.docker.com | sh`) and `sqlite3`.
2. Point a DNS A record (e.g. `commongood.example.org`) at the droplet's IP.
3. Copy this folder to `/opt/commongood`.
4. `cp .env.example .env` and fill it in. Set `SECRET_KEY` (`openssl rand -hex 32`), set `BASE_URL`
   to `https://your-domain`, and add your SMTP and Twilio credentials.
5. `echo DOMAIN=commongood.example.org > deploy/.env`
6. `mkdir -p data && chown 1000 data`
7. `docker compose -f deploy/docker-compose.yml up -d --build`. Caddy obtains the HTTPS certificate.
8. `crontab deploy/crontab` sets up the daily reminders and overdue check, plus nightly backups to `/opt/commongood/backups`.
9. Register, then make yourself an admin:
   `docker compose -f deploy/docker-compose.yml exec app python -m app.cli make-admin you@example.com`

Also turn on DigitalOcean's droplet backups, or copy `backups/` off the machine.

### Twilio
Buy a number and complete **A2P 10DLC registration** (required for texting US phones from an
app). Then set `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN` and `TWILIO_FROM_NUMBER` (e.g. `+17605551234`).

## Layout
```
app/main.py           app setup, error pages
app/models.py         User, Category, Item, Loan, Flag
app/services.py       availability, loan rules, flags, overdue sweep
app/address.py        Heritage Palms address check
app/notify.py         email + SMS
app/photos.py         resize + metadata stripping
app/routes_*.py       pages
app/cli.py            init-db, make-admin, daily
config/               categories.yaml, hp_streets.yaml
deploy/               docker-compose, Caddyfile, crontab, backup script
```
