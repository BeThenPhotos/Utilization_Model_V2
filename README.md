# Engineering Consulting Team Utilization Forecasting

A Streamlit web app for forecasting team utilization across four staff
pools (Management, Project Management, Field Staff, Support). Helps
leadership answer:

1. What workload is coming from budgeted growth?
2. What is each pool's current and projected utilization?
3. When should we hire?
4. How do hires, promotions, or departures change the picture?

## Quick start

```bash
pip install -r requirements.txt
python -m streamlit run app.py
```

(Using `python -m streamlit` instead of bare `streamlit` avoids needing
the Python `Scripts/` directory on your PATH.)

On Windows you can also double-click `run_app.bat` -- it will install
requirements on first run and launch the app.

The first launch creates `data/utilization.db` and seeds it with a
realistic ~25-FTE consulting team, twelve months of budget, and two
months of actuals so you can see the dashboard immediately.

## Pages

- **Dashboard** -- KPI cards, the 4-bar-per-month utilization chart with
  an overlaid blended target curve, and hiring signals.
- **Budget & Forecast** -- Edit or import the annual budget (monthly
  billable hours and per-role headcount).
- **Actuals** -- Upload monthly actual hours and headcount. After three
  completed months, a rolling 3-month demand factor is applied to the
  remaining forecast.
- **What-If Simulator** -- Add hypothetical hires or override hours and
  see the dashboard update live. Save named scenarios to revisit them.
- **People & Staffing** -- Manage role targets, hires, departures, and
  promotions.
- **Settings** -- Pool billable split (validated to 100%), ramp curve,
  standard weekly hours, target thresholds, and the forecast horizon.

## How utilization is calculated

For each month and each pool:

```
headcount      = sum over roles of (FTE * share_to_pool)
productive_FTE = headcount minus ramp drag for any FTE still ramping
available_hrs  = productive_FTE * std_hrs_per_week * weeks_in_month
allocated_hrs  = total_billable_hours * billable_split[pool]
utilization    = allocated_hrs / available_hrs
target         = headcount-weighted average of role targets in the pool
```

Team Leaders contribute 50% to Management and 50% to Project Management;
Project Coordinators contribute 50% to Project Management and 50% to
Field Staff. Both their headcount and their contribution to each pool's
target are weighted accordingly.

## Database

SQLite, single file at `data/utilization.db`. The schema is defined in
`db/schema.py`. To start over from a clean state, use the
"Reset to sample data" button in Settings.

In a hosted environment (e.g. Railway with a mounted Volume) override
the path with the `UTILIZATION_DB_PATH` env var, e.g.
`/data/utilization.db`. The parent directory is created automatically
on first use.

## Deploy to Railway

This repo is Railway-ready. Steps:

1. **Create the project**
   - Push this repo to GitHub (or wherever Railway can pull from).
   - In Railway: New Project -> Deploy from GitHub repo -> select this repo.
   - Railway's Nixpacks builder auto-detects `requirements.txt` + `runtime.txt`
     and uses the `Procfile` to start the app.

2. **Mount a Volume for the SQLite database**
   - Without a Volume, the database file is wiped on every redeploy.
   - In the service's settings: Volumes -> New Volume -> mount path `/data`.
   - Add an env var: `UTILIZATION_DB_PATH=/data/utilization.db`.

3. **Set the access password**
   - Add an env var: `APP_PASSWORD=<some-strong-shared-password>`.
   - Without this, the URL is publicly accessible to anyone who guesses it.
   - The gate is a single shared password (suitable for a small team). For
     per-user accounts and audit trails, swap in `streamlit-authenticator`
     or front the service with Cloudflare Access / similar SSO.

4. **First-run seeding**
   - On first start the database is empty -> the seeder runs.
   - Because `samples/*.xlsx` is gitignored, the workbook seeder is skipped
     and the synthetic ~25-FTE sample data loads instead. That's appropriate
     for a deployment -- no real personnel data ships in the repo.
   - Once the app is up, go to Settings -> Reset to sample data, then upload
     your real Personnel Workbook via Budget & Forecast -> Personnel Workbook
     to seed your actual baseline.

5. **Verify**
   - Open the Railway-provided URL.
   - Sign in with the password.
   - Confirm the Dashboard renders, then check `data/utilization.db` survives
     a redeploy by hitting "Save split" or similar and rebuilding the service.

### Environment variables summary

| Var | Required | Default | Purpose |
|---|---|---|---|
| `PORT` | provided by Railway | -- | HTTP port to bind |
| `UTILIZATION_DB_PATH` | recommended | `data/utilization.db` | Path to SQLite file (set to `/data/utilization.db` when using a Volume) |
| `APP_PASSWORD` | recommended | (no auth) | Shared password gate. Unset = open access |

## Project structure

```
app.py                     Streamlit entrypoint and sidebar router
data/utilization.db        SQLite database (auto-created)
db/
  schema.py                Table DDL and connection helpers
  seed.py                  Sample-data seeder
services/
  repository.py            CRUD wrappers
  engine.py                Calculation engine (returns long-form DataFrame)
  importers.py             CSV / XLSX parsers
  dates.py                 YearMonth, weeks-in-month helpers
ui/
  charts.py                Plotly figure builders
pages_/
  dashboard.py
  budget.py
  actuals.py
  whatif.py
  people.py
  settings.py
```
