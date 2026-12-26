# Pécule

A single-user, local-first portfolio tracker: one page showing what you own,
what it cost, what it is worth today and what selling has already earned, in EUR.

- **Purchases** ("lots") are entered by hand: ISIN, date, quantity, unit price, fees,
  and the **Envelope** they were bought in ("compte" in the interface: PEA, CTO,
  assurance-vie…). Envelopes are managed in Paramètres, with their fees and the
  tax due on their gains if they were emptied today (defaults per type, editable).
- **Sales** are entered from the position they reduce ("Vendre"). They consume the
  oldest purchases of the same asset in the same Envelope first (FIFO), and can
  never exceed what was held on their date. The "Ventes" section lists them with
  their realized P/L, including those of positions sold in full, which leave the
  rest of the dashboard.
- **Income** ("Revenus": dividends, reinvested dividends, interest, compensation) is imported from a
  CSV file ("Importer des dividendes", in Paramètres). A preview shows what each row will do before
  anything is written, and importing the same file twice adds nothing. A reinvested dividend
  creates its DRIP purchase, or is attached to the one you already typed. Income is listed on the
  dashboard and on the page of its asset. It counts in the total gain, the total performance and
  the gain of each period, on its payment date; the unrealised and realized P/L stay without it.
- **CSV imports** (Paramètres): purchases and sales, Envelopes and income, each with a template to
  download and the same preview. The three exports rebuild everything in an empty database.
- **Dividends** ("Dividendes", in the navigation): what was received this year and in total (net),
  what is expected over 12 months (gross) and the yield on cost; those that should
  have been paid and were not ("En attente"); a chart of the dividends expected month by month,
  stacked by Envelope, with every one of them behind "Afficher le détail"; and everything received, by
  Envelope, asset and year, with a yearly chart. An amount that is not published is marked "estimé".
- **Tax report** ("Fiscalité", in the navigation): choose a tax country and a year to see the estimated
  tax, what it is made of, and each amount to declare with its form, its box and the rows behind it.
  It prints (or saves as a PDF from the browser) and downloads as a CSV. For now: France, income of
  2025. Always an estimate to check: see [Tax report](#tax-report).
- **Page of an asset** ("Ouvrir la fiche", in the expanded row and the "⋯" menu, or its name in
  "Ventes"): the same key figures and chart as the dashboard, its position in each Envelope, all
  its purchases with subtotals by origin, all its sales, its costs, FX effect and codes.
  Purchases and sales are edited and deleted there. It also exists for an asset sold in full.
- **Dashboard**: the total value, the gain over the chosen period ("Gain YTD") and the total
  gain first, the other figures behind "Plus de chiffres". Then a short positions table: each row has its actions in a "⋯"
  menu. Sales and allocation donuts (by asset, type, currency) close the page.
- **Value over time**: the value of the selection and its net contributions ("Versements":
  purchases minus sales, fees counted) on one chart, over 1 week to 5 years or since the first
  purchase. The gap between the two lines, plus the income that was not reinvested, is the total
  gain; the tooltip states the income. An asset without past prices is
  drawn from the prices you typed, and the chart then says "historique estimé".
- **Performance over time**: a second view of the same chart, from 0 % at the start of the period
  to the percentage of the key figure.
- **Net contributions over time** ("Versements"): a third view, with what was put in since the
  first purchase, and what was added during the period.
- **"Détailler"** splits any of the three views one level down: the portfolio by Envelope, an
  Envelope by asset. It shows the five largest and "Autres" for the rest, assets sold since
  included. Values and net contributions are stacked up to the total, performances are laid
  over each other.
- **Period gain**: what each asset, each Envelope and the whole portfolio gained over the
  period chosen on the chart, purchases and sales excluded, in € and as a percentage of the
  starting value plus what was bought since: buying more is never a gain.
- **One selection** drives that page: "Tous", or one Envelope picked in the bar at the
  top, then one asset by clicking its row, which also expands a summary. A breadcrumb
  ("Tous › PEA › Microsoft") goes back up. Opening the app starts at "Tous".
- **Origin** of each purchase: standard, ESPP, RSU or DRIP, with a subtotal per
  origin on the page of the asset and a filter ("Filtrer") that combines with the selection.
  The market price on the acquisition date gives the discount gain of an ESPP, shown as a
  part of the P/L.
- **Estimated costs**: what each Position costs per year (Envelope fees and the
  asset's ongoing charges) and what selling it today would cost (order fee and
  tax on the gain), shown beside the P/L, never subtracted from it.
- **Private mode** (the eye in the top bar) hides every amount and quantity, and leaves the
  percentages and the prices per share. The forms and the CSV export hide nothing.
- **Foreign currencies**: the P/L of a USD or GBP Position, purchase or sale is split
  into local performance and FX effect.
- **Prices** come from Yahoo Finance, **FX rates** from the ECB (Frankfurter API).
  Both are cached in SQLite, so the page always renders, even offline.

The interface is in French or in English, chosen in Paramètres ("Settings"). Code, comments and
documentation are in English; this page quotes the French interface.

Stack: Python 3.11+, FastAPI, SQLAlchemy 2, SQLite, Pydantic v2, Jinja2 + HTMX +
Alpine.js + Chart.js. No Node, no build step, no login.

## Quick start

```bash
python -m venv .venv
```

```bash
source .venv/bin/activate
```

```bash
pip install -r requirements.txt
```

```bash
uvicorn app.main:app --reload
```

Open <http://127.0.0.1:8000>. The database `./data/portfolio.db` is created on
first start. On Windows, activate the environment with
`.venv\Scripts\Activate.ps1` instead of the `source` line.

In VS Code, the "Pécule: uvicorn (debug)" launch configuration does the same
with the debugger attached (`.vscode/launch.json`).

### Try it with demo data, offline

One command on macOS or Linux (needs Python 3.11 or newer; it sets up `.venv`,
the demo database and the server, and never touches `data/portfolio.db`):

```bash
./run_demo.sh
```

Then open <http://127.0.0.1:8000>. The manual steps are below.

The dividends demo is another database, `data/demo_dividendes.db`, with fictional accounts, fixed
prices and a date frozen on 30/06/2026:

```bash
./run_demo.sh dividendes
```

It starts without any income: import `fixtures/dividendes_demo.csv` from Paramètres, then
`fixtures/dividendes_demo_doublon.csv` to see a duplicate. "Dividendes" then shows 29,62 € received
in 2026, 225,62 € in total, 210,53 € expected and a yield on cost of 2,37 %. To start again, stop the server and
delete `data/demo_dividendes.db`.

The mock providers return fixed prices, so no network is needed. Use a separate
database file to keep the demo away from your real data:

```bash
DATABASE_URL=sqlite:///./data/demo.db PRICE_PROVIDER=mock python -m app.seed_demo
```

```bash
DATABASE_URL=sqlite:///./data/demo.db PRICE_PROVIDER=mock uvicorn app.main:app --reload
```

PowerShell sets variables differently: run `$env:DATABASE_URL="sqlite:///./data/demo.db"`
and `$env:PRICE_PROVIDER="mock"` first, then the two commands without the prefix.

The demo holds Microsoft (USD, two purchases), an MSCI World ETF bought in
Amsterdam (EUR), the same ETF bought in London where it is quoted in pence
(GBX), and an unlisted fund whose price is typed by hand. Two more ETFs show
sales: one sold in part, over two purchases, and one bought and sold in USD, now
a closed position. They sit in three Envelopes: two CTOs at two brokers and a PER.
The empty "Compte par défaut" that every database starts with is listed too; delete
it in Paramètres if you like.
A demo database created by an older version keeps its old content: delete
`data/demo.db` to get the current one.

## Configuration

Copy `.env.example` to `.env` and edit it. Every variable is optional.

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./data/portfolio.db` | SQLite file. |
| `PRICE_PROVIDER` | `yahoo` | `yahoo` (live, through yfinance), `mock` (offline, deterministic) or `demo` (offline, prices of the dividends demo). |
| `FX_PROVIDER` | `auto` | `auto`, `frankfurter`, `yahoo`, `mock` or `demo`. `auto` means Frankfurter with a Yahoo fallback, or the same as `PRICE_PROVIDER` when that is `mock` or `demo`. |
| `DEMO_TODAY` | none | Date (`2026-06-30`) the app takes for today. Refused unless `PRICE_PROVIDER=demo`. |
| `FRANKFURTER_BASE_URL` | `https://api.frankfurter.dev/v1` | Base URL of the ECB rates API. |
| `HTTP_TIMEOUT_SECONDS` | `5` | Timeout of every outgoing request. |
| `PRICE_TTL_MINUTES` | `15` | On-demand refreshes skip anything fetched more recently. |
| `STALE_AFTER_HOURS` | `24` | Age after which a price gets the "périmé" badge. |
| `BACKGROUND_REFRESH_HOURS` | `6` | Period of the in-process refresh; `0` disables it. |
| `DISPLAY_TIMEZONE` | `Europe/Amsterdam` | Time zone of displayed times and of "today". |
| `ALLOWED_HOSTS` | `127.0.0.1,localhost` | Host names the app answers to. |

There is no authentication: keep the app bound to `127.0.0.1` (uvicorn's default).

## Interface language

The app speaks French, or British English. Choose in Paramètres, under "Affichage" ("Display"):
"Langue / Language". The choice applies at once to every page, form error, chart and tooltip.
What you typed or imported, the addresses, the legal names of the Envelope types (PEA, CTO…) and
the CSV files stay the same in both languages.

The choice is kept in the `pecule_language` cookie (`fr` or `en`), read by the server before it
writes a page. No cookie, or another value, means French, whatever the browser asks for. Numbers
are written and read as the language does:

| | French | English |
|---|---|---|
| Amount | `1 234,56 €` | `€1,234.56` |
| Negative | `−5,00 €` | `−€5.00` |
| Currency without symbol | `12,00 CHF` | `CHF 12.00` |
| Percentage | `+23,83 %` | `+23.83%` |
| Date | `15/03/2024` | `15/03/2024` |
| Month | `Août 2026` | `August 2026` |

In a form, English takes the point as decimal separator and accepts a comma only between
thousands (`1,234.56`); `1,5` is refused. A form is read in the language it was shown in.

To add a text, write it in French inside `t("…")` (`tn` for a plural, `N_` for one translated
later, `pecule.t` in a script or an Alpine expression), with whole sentences and `{placeholders}`.
The translation goes in `app/translations.py`; `tests/test_translations.py` fails when one
is missing. When one French text has two meanings, a `##` suffix, never shown, tells them apart:
`"Actions##titres"` (see `docs/adr/0004-home-made-translation-catalogue.md`).

## How prices and FX rates are refreshed

- Every refresh writes **today's row** per asset in `price_history` and per
  currency in `fx_rates` (insert or update), so the tables hold one row per day.
- **Page load**: the page renders at once from the cache; if something is older
  than `PRICE_TTL_MINUTES`, the browser then asks for a refresh in the background.
- A request that fails is tried a second time, a moment later. Only a second failure counts.
- **"Actualiser" button**: same refresh, and it also retries tickers that just failed.
- **Background task**: every `BACKGROUND_REFRESH_HOURS` while the server runs.
- **Failures never break the page**: the last known price stays, with a
  "périmé" badge whose tooltip gives the reason.
- An FX rate is "units of foreign currency per 1 EUR" (EUR/USD = 1.09). For a
  weekend or holiday, the rate of the last previous business day is used.

### Past prices, for the curves

- The dashboard or the page of an asset, once displayed, fetches in the background the past closes and rates it
  misses: one request per asset (from its first purchase to yesterday) and one per
  foreign currency. An earlier purchase, or days without the app, are filled the same way.
- They are stored in the same two tables, marked `…-history` in `source`: daily for the last
  3 months, before that one per week, plus the last of each year and those of the days
  you traded.
- They never replace an existing row, and never count as the current price: "Dernier
  cours" and the "périmé" badge ignore them.
- They are asked for after today's prices, not at the same time. When some cannot be fetched,
  the chart names them and offers "Réessayer". Once stored, no request is needed to draw a curve.

### Dividends published by Yahoo

- The background task and `python -m app.refresh` also store what Yahoo publishes about the
  assets you hold, or sold less than 12 months ago: past dividends, and the date of the next one
  when it is announced.
- "Dividendes" reads the database only. When an asset was not read for 24 hours, or a rate is not of
  today, the page asks for it in the background once displayed, then updates its figures. If Yahoo fails, the last known
  figures stay, the page names what is concerned and offers "Réessayer"; otherwise they are
  tried again after `PRICE_TTL_MINUTES`.
- What to expect is worked out from them at each reading: every dividend is expected again a year
  later, on the quantity held the day before the ex-dividend date. An announced date replaces the
  closest estimate, within 30 days.
- An imported dividend settles the closest earlier ex-dividend date, up to 120 days. One that
  nothing settles is pending, then "not received" after 60 days. An asset without Yahoo data
  expects nothing. Yahoo never creates income: only your imports do.

**After a stock split, correct your purchases**: edit each one bought before it, with the new
quantity and the new price per share (10 shares at 100 € become 20 at 50 €), and the sales made
before it the same way. Yahoo rewrites its past dividends per share for the split; with the old
quantity, the expected amounts would be wrong.

**Bonus shares** ("attribution gratuite"): enter the shares received as a purchase at 0 € on the day of
the allotment. When there are none, because you were paid in cash, there is nothing to enter but that
income ("indemnité").

### Refresh from cron

`python -m app.refresh` refreshes everything once, ignoring the cache, and fetches the
missing past prices and the dividends. It exits with code 1 if a current price or rate could
not be fetched.

```bash
crontab -e
```

```
# Every weekday at 18:10, after the European close
10 18 * * 1-5  cd /path/to/Finance && .venv/bin/python -m app.refresh >> data/refresh.log 2>&1
```

On Windows, the equivalent is a Task Scheduler task running
`.venv\Scripts\python.exe -m app.refresh` with the project folder as its
start directory.

## Importing from CSV files

Paramètres groups three imports, each with a template to download. Import them in this order:

| Import | Page | Format |
|---|---|---|
| Accounts ("Importer des comptes") | `/import/envelopes` | the one of `/export/envelopes.csv` |
| Purchases and sales ("Importer des achats et des ventes") | `/import/transactions` | the one of `/export/transactions.csv` |
| Dividends, interest and compensation ("Importer des dividendes") | `/income/import` | the one of `/export/income.csv` |

What they have in common:

- A preview says what each row will do. Nothing is written before you confirm it, then everything
  it announces is saved, or nothing.
- The file is in UTF-8. Commas separate the columns, with decimal points and `yyyy-mm-dd` dates;
  or semicolons do, and decimal commas and `dd/mm/yyyy` dates are read too: in a French Excel,
  save as "CSV UTF-8". The order of the columns is free.
- The example rows of a template are recognised by their account, `EXEMPLE - ligne a supprimer`,
  and never imported. Put the name of your own account there.
- Importing the same file twice adds nothing.
- An invalid row is reported with its line number and left out; the others can still be imported.

### Accounts

Only `name` and `envelope_type` are required. `country` is the ISO code of the country where the
account is held (`FR`, `DE`…; `ZZ` for one that is not listed). Names are unique: a row whose name is already taken
is left out when it says the same, refused otherwise. The "Compte par défaut" of a new database, if
you never used or changed it, gives way to the accounts of the file.

### Purchases and sales

- Required: `isin`, `name`, `asset_type`, `currency`, `type` (`buy` or `sell`), `trade_date`,
  `quantity`, `unit_price`, `envelope`. The technical columns of the export are optional.
- `envelope` is the name of an existing account; otherwise the row is blocked until you create or
  import it.
- A row identical to a purchase or sale already saved, or to another row of the file, is left out
  unless you tick it. Rows of one file with different `transaction_id` are different orders.
- A sale above the open quantity at its date is refused. The whole file is judged together with what
  is already saved, purchases before sales on the same day.
- An empty `fx_rate` is fetched at the trade date. If one cannot be, nothing is saved.
- `currency` is `GBX` for an asset quoted in pence, or `GBP` with a `price_scale` of 0.01. The
  prices of the file are in pounds either way.
- Without a `ticker`, the price of the asset is typed by hand (`manual_price` is 1). The prices
  typed so far are in `typed_prices`, on its first row (`2026-06-01=13.0 2026-11-16=14.1`).
- An asset already known keeps its name, ticker and other properties.

### Dividends and other income

These columns are required (`fixtures/dividendes_demo.csv` is an example):

```
date_paiement;compte;type;titre;isin;devise;brut;retenue;net;parts_reinvesties;valeur_liquidative;source
```

- `type` is `dividende`, `dividende_reinvesti`, `interet` or `indemnite`.
- `net` must be `brut - retenue`, to the cent. A negative `retenue` is a refund, a negative `net`
  a cancellation.
- `compte` is the name of an account; the preview asks which one an unknown name stands for.
- `parts_reinvesties` and `valeur_liquidative` are for a reinvested dividend, whose asset must
  already have a purchase in that account.
- Two identical rows in one file are reported as a duplicate, imported only if you tick it.
- An income whose asset was never bought in that account is kept without an asset, and attached
  when you enter the first purchase.

A purchase that comes from a reinvested dividend is read-only, except its quantity (after a stock
split), and is deleted with its income.

## Backup

Everything lives in one file, `data/portfolio.db`. SQLite's online backup is
safe while the app is running and needs nothing but Python:

```bash
python -c "import sqlite3; src = sqlite3.connect('data/portfolio.db'); dst = sqlite3.connect('data/portfolio-backup.db'); src.backup(dst); dst.close(); src.close()"
```

When a new version changes the database schema, the app makes such a copy by itself
before migrating, in `data/backups/`, and refuses to start if the copy is not
faithful. Old copies are never deleted: remove them when you no longer want them.

To restore, stop the app and copy the backup over `data/portfolio.db`.

As a second, human-readable safety net, **Paramètres > Exporter CSV** downloads
every purchase and sale (also available at `/export/transactions.csv`), and **Exporter les
comptes** every Envelope with its fees and exit tax (`/export/envelopes.csv`). **Exporter les
revenus** (`/export/income.csv`) the income. The CSV holds what you typed; prices and rates are a
cache and can always be fetched again.

To rebuild everything in an empty database, import the three files: accounts, then purchases and
sales, then income. Only the ids and the creation dates are lost. Two
income rows that are identical have to be ticked again. A file holds 500 kB, about 3,000 purchases
and sales: split a larger one, the oldest rows first.

## Tests and lint

```bash
pytest
```

```bash
ruff check . && ruff format --check .
```

The tests run offline on temporary databases: Yahoo and Frankfurter are replaced
by fakes, and the mock providers are deterministic.

## Check the live providers

```bash
python -m app.smoke_live
```

This asks the real Yahoo Finance and Frankfurter services a few known questions
and prints the answers (nothing is written to the database). Run it if prices
stop updating: Yahoo has no official API and changes without notice.

## Calculation rules

All maths is in `app/calc.py` (pure functions, no I/O), except the gains over
time, in `app/gains.py`, and the expected dividends, in `app/dividends.py`. Per purchase, with
`r_buy` the FX rate at purchase and `r_now` the current one (both 1 for EUR):

```
cost_eur   = (qty * unit_price + fees) / r_buy
value_eur  = qty * last_price * price_scale / r_now
pl_eur     = value_eur - cost_eur            pl_pct = pl_eur / cost_eur
local_perf = value_local / cost_local - 1    fx_effect = r_buy / r_now - 1
(1 + local_perf) * (1 + fx_effect) - 1 == pl_pct
```

Per asset, quantities and EUR amounts are summed and percentages are
recomputed from the sums (never averaged). PRU = total EUR cost / total quantity.
These figures are an unrealised gain, **excluding dividends**: income is added in the total gain,
the total performance and the gain of a period only.

A sale takes its quantity from the oldest purchases first (FIFO), each with its
share of the purchase fees, and the rules above then cover what is left. With
`r_sale` the FX rate on the day of the sale:

```
proceeds_eur = (qty * unit_price - fees) / r_sale
realized_pl  = proceeds_eur - cost_eur of the quantity sold
total_gain   = pl_eur + realized_pl + income
total_pct    = total_gain / cost_eur of everything ever bought
```

On "Dividendes", the yield on cost is the gross amount expected over 12 months, at today's rates,
divided by the `cost_eur` of the open positions with at least one dividend in that plan.

`income` is the net amount of each payment, at the FX rate of its payment date. A purchase paid
for by an imported reinvested dividend is left out of "everything ever bought" and of the net
contributions; a DRIP purchase you typed without its income is not
(see `docs/adr/0002-income-counts-in-gains-not-contributions.md`).

FIFO is a convention of this app: the realized P/L is a performance figure, not
the taxable gain (see `docs/adr/0001-derived-fifo-allocation.md`).

Over time, for the curves, quantities come from the purchases and sales up to each day:

```
value(day)             = sum of quantity * price / fx_rate, all three on that day
net_contributions(day) = cost_eur of everything bought - proceeds_eur of everything sold
total_gain(day)        = value - net_contributions + income received so far and not reinvested
```

Over a Period, from the closing value of its first day to today:

```
period_gain        = value(end) - value(start) - purchases + sales + income in between, fees counted
invested           = value(start) + purchases of the Period, fees counted
period_performance = period_gain / invested
```

A Period that starts before the first purchase starts at that purchase, which then counts in
full: "Depuis l'achat", the period gain is the total gain, income paid before that purchase
included. `period_performance` is then `total_pct`. Income is never
capital: it does not change `invested`. When nothing was held nor bought there is no percentage.

## Tax report

`app/taxation.py` holds its maths, `app/tax_rules.py` the rules of each country and year with their
official sources, which the page links to. A year without rules has no report: those of another year
are never used. For France:

```
average      = cost_eur of everything bought so far / quantity, purchase fees included;
               a sale leaves it unchanged
taxable_gain = proceeds_eur - quantity sold * average
tax          = gains * (income tax + social charges on gains)
             + gross dividends and interest * (income tax + social charges on them)
             - foreign tax credit
```

- The average is per security (ISIN) and per account. The realized P/L of the rest of the app stays
  FIFO: the report shows both (see `docs/adr/0003-taxable-gain-computed-beside-fifo.md`).
- Only the CTO is taxed each year. PEA, PEA-PME, assurance-vie and PER are taxed when money is
  withdrawn, which Pécule does not track.
- Losses only lower gains, first those of the year, then the previous ones you typed.
- The foreign tax credit stops at the rate of the tax treaty, and at the French tax.
- Two details are optional, per year: previous losses, and tax already paid. Without them, or when an
  account has no country, the report is shown as "Incomplet". They are not in the CSV exports: only
  the backup of the database holds them.
- Private mode hides the amounts on the page, not in the printable page nor in the CSV.

In the CSV, the rows `average_purchase` and `average_sale` with the `sale_id` of a `sale` are what
its average price is made of. Each box is the sum of its rows: `box` for the gross amount or the
gain, `credit_box` for the credit, `net_box` for the net amount. The rows of a loss are
negative; the box holds it without its sign. `to_check` is `asset_type` for a dividend from a security
that Pécule does not know: it is counted as one from a share, and may be one from a fund.

## Project layout

```
app/
  main.py            application factory, background refresh task
  config.py          settings (.env)
  db.py, models.py   SQLAlchemy engine and tables
  calc.py            portfolio maths (pure)
  gains.py           Total gain, Period gains and points of the chart (pure)
  dividends.py       expected and pending dividends (pure)
  splits.py          past closes around a share split (pure)
  taxation.py        weighted average price, losses, foreign tax credit (pure)
  tax_rules.py       tax rules per country and year, with their sources
  countries.py       countries an account can be held in
  isin.py            ISIN check digit
  schemas.py         validation of the purchase, sale and envelope forms
  formatting.py      number, amount and date formatting, per Interface language
  i18n.py            Interface language of the request, t() and plurals
  translations.py    the English catalogue, keyed by the French text
  security.py        Host and Origin checks
  providers/         base.py (interfaces), yahoo.py, frankfurter.py, mock.py, demo.py
  web.py             helpers shared by the routers
  timeutil.py        dates and time zone
  services/          pricing.py (refresh), backfill.py (past prices), fetching.py, fx.py, portfolio.py, lots.py, sales.py,
                     history.py (replays purchases and sales),
                     curves.py (value over time, its parts, period gains), envelopes.py, export.py,
                     csv_file.py (reading any CSV file), import_templates.py,
                     income.py, income_file.py (CSV format), income_import.py (preview, import),
                     transaction_file.py, transaction_import.py, envelope_import.py (same roles),
                     expected.py (published dividends: refresh, what is expected),
                     dividends_page.py (what "Dividendes" shows), tax_report.py (the Tax report),
                     tax_report_file.py (its CSV)
  routers/           pages.py, lots.py, sales.py, income.py, imports.py, tax.py, settings.py (Paramètres, Comptes),
                     fragments.py (HTMX)
  templates/, static/  static/js/format.js: texts and formats of the script
  refresh.py         python -m app.refresh
  seed_demo.py       python -m app.seed_demo
  seed_dividends.py  python -m app.seed_dividends
  smoke_live.py      python -m app.smoke_live
fixtures/            fictional data of the dividends demo
tests/
```

`DECISIONS.md` lists the choices made where the specification left room,
`GLOSSARY.md` the vocabulary, `docs/adr/` the larger design decisions.

## Verification report (17 November 2026)

This report describes the first version, before Envelopes, origins and sales.

- `pytest`: 128 tests pass. They cover ISIN validation, the reference vectors,
  the FX decomposition identity (randomised), GBX scaling, the weekend FX
  fallback, CRUD routes, page rendering and provider failures.
- `ruff check` and `ruff format --check`: clean.
- Fresh virtual environment built from `requirements.txt`: tests pass, and the
  app starts with its default settings and creates `data/portfolio.db`.
- Demo seeded with `PRICE_PROVIDER=mock`, server started, every page and
  fragment requested: HTTP 200 with the expected content. The dashboard shows
  the reference figures (MSFT: value 6 818,18 €, P/L +1 172,98 €, +20,78 %).
- Browser check (headless Chromium, libraries loaded from the real CDN with
  their integrity hashes): 42 scripted checks covering add, edit of the manual
  price, delete, the toggles, sorting, refresh and the theme; no console error.
  Screenshots reviewed at 1440, 900 and 390 px, dark and light.
- **Live smoke test: done.** `python -m app.smoke_live`, then the app itself
  with `PRICE_PROVIDER=yahoo`, against the real services:

  | Check | Result |
  |---|---|
  | Yahoo, ISIN lookup through `yfinance.Search` | Works, but returns one listing per ISIN (IWDA.L, USD, for IE00B4L5Y983). |
  | Yahoo, other exchanges of the same security | Found by searching the long name: IWDA.AS, EUNL.DE, SWDA.MI, SWDA.L, SWDA.SW. |
  | Yahoo, search endpoint called with httpx (the fallback) | Works. An unknown ISIN gives an empty list. |
  | Yahoo, quotes | MSFT 517,99 USD; IWDA.AS 129,99 EUR; SWDA.L 10 849 GBp, stored as 108,49 GBP with `price_scale` 0.01. |
  | Frankfurter, Saturday 2024-03-16, EUR/USD | 1.0892 dated 2024-03-15: the API returns the previous business day by itself. |
  | Yahoo FX fallback (`EURUSD=X`), same date | 1.0883 dated 2024-03-15. |

## Known limitations

- Stock splits: until you correct your purchases, or enter the new shares, the current value is wrong.
  Past prices follow what you typed, by comparing your purchase prices with the closes of the day.
  Purchases corrected for a very small allotment (5 % or less) are not recognized: enter such
  shares at 0 €.
- Beyond 3 months, one close per week is stored: "1A" and "5A" can start from a close a few days
  older than their first day.
- The percentage of a period ignores how long the money was there: a large purchase made yesterday
  lowers it at once. Selling to buy something else counts the same money twice, which lowers it too.
- Cash is not tracked: a dividend paid in cash and used to buy shares adds to "Versements" like any
  purchase. The total gain stays right.
- Income without an asset (interest) counts for its Envelope but for no asset: the gains of the
  assets then add up to less than the gain of the Envelope. "Gain total" states that part.
- "Rechercher la cotation" finds listings on other exchanges by name. They are
  flagged "même nom, ISIN à vérifier": Yahoo can return a different line of the
  same company (an ADR, for instance), so check the ticker before saving.
- Yahoo Finance is an unofficial source: it can rate-limit or change its
  answers. Prices are then kept and flagged as stale.
- The ECB publishes rates for about 30 currencies, once per business day. Other
  currencies fall back to Yahoo.
- ISIN, exchange and currency of an existing purchase cannot be edited, nor the
  asset and the Envelope of a sale: delete it and enter it again.
- The reason of a failed refresh is kept in memory, so it is lost on restart
  and a failure in the cron command is not shown in the web page.
- HTMX, Alpine.js and Chart.js load from a CDN: the first page view needs
  Internet access (the browser cache covers later ones).
- Amounts are floats, rounded for display only: check the tax report before you copy a figure from it.
- The tax report leaves out the progressive scale, the contribution on high incomes, withdrawals from
  a PEA, an assurance-vie or a PER, and accounts that Pécule does not know.
