# Undercurrent

> **Undercurrent — what moves beneath the tape.**

A nightly analysis site for the Warsaw Stock Exchange (GPW + NewConnect). Every trading
evening it reads every ESPI/EBI current report, picks out the events that matter (insider
transactions, holder threshold crossings, price-sensitive inside information), and shows how
that kind of event has moved prices in the past, measured honestly and after costs. Every
stock has a chart with classic indicators and the pipeline's own measures (volatility, beta,
the day's surprise), and a screener lists them all, with each preset tested like the reports.
One Telegram message and a static site, rebuilt every night by GitHub Actions.

**Not investment advice. Historical statistics only.**

![The market page](assets/design/market.jpg)

*The market page, built from the lake on 12 November 2026. The live site is at
https://almera-vs.github.io/undercurrent/ in Polish, with an English version at
https://almera-vs.github.io/undercurrent/en/. Report titles are always shown as published,
in Polish.*

## How it works

```mermaid
flowchart LR
  A[gpw.pl / newconnect.pl<br/>ESPI-EBI listings + report pages] -->|polite HTTP ≤1 req/s| B[bronze Parquet<br/>immutable daily partitions]
  P[GPW quote archive<br/>NC daily stats file] --> B
  B --> C[parse + classify<br/>rule-based, no ML]
  C --> D[dbt-duckdb<br/>silver → gold + data tests]
  D --> E[event study<br/>excess return vs WIG, bootstrap, BH-FDR,<br/>walk-forward, deflated Sharpe]
  E --> F[static site<br/>GitHub Pages]
  E --> G[Telegram digest]
  B -. committed to .-> H[(data branch)]
```

1. **Ingest** (`ingest.py`): the day's report listing from gpw.pl and newconnect.pl, each
   current report's page (legal basis, subject, body, attachment list), the GPW share and
   index archive, and the NewConnect daily file. For insider reports, the attached MAR
   notification form is read from a portal copy (`portals.py`, `forms.py`). Written to
   `bronze/<table>/date=…/part-N.parquet`. Partitions are never rewritten, and re-runs are
   idempotent.
2. **Parse & classify** (`classify.py`, `parse.py`, `resolve.py`): legal basis → signal type,
   keyword sub-types, insider fields from the notification form (or the report text when no
   form is found), issuer → ISIN.
3. **dbt** (`dbt/`): silver reports and prices, adjusted prices from the exchange's own
   reference prices, events aligned to the trading calendar, and data tests, including the
   "no > 35 % jump without a trade" gate.
4. **Study** (`study.py`): excess returns vs WIG, 95 % bootstrap CIs, Benjamini–Hochberg q-values,
   expanding-window walk-forward after costs (2.0 % GPW, 5.2 % NewConnect), deflated Sharpe, and a
   verdict per signal. Only stocks a reader could buy count: median close of at least
   0.50 zł and median daily turnover of at least 10,000 zł before the event.
   **Stock of the week** (`pick.py`, `pick_features.py`): ridge regression on the ranks of
   trend, risk, liquidity and news-flow features picks the liquid WIG stock with the highest
   expected 20-session result against WIG. It is tested walk-forward after costs against
   momentum and the whole universe, and keeps a live record that is never rewritten.
   Point-in-time and byte-for-byte reproducible.
   **Market state** (`vol.py`, `beta.py`, `regime.py`, `market_state.py`): one row per stock
   and session with GARCH volatility, Kalman betas to WIG and bonds, the session's surprise,
   the market regime, liquidity and a per-stock trading cost: the one shared input, so every
   page reads one set of numbers. The stock of the week reads it, puts a self-correcting 90 %
   band on every forecast, keeps an append-only ledger of them, and holds a weekly basket of
   the 15 best forecasts, each kept until it leaves the best 45 (`basket.py`); event pages
   show the same forecast. **Reactions** (`reactions.py`) measure how much each kind of
   report, quarterly reports included, moves the price on its own day against days without
   news; the digest lists the day's reports that came with a big move.
5. **Analysis pages** (`ta.py`, `stock_export.py`, `setups.py`, `risk.py`, `sectors.py`,
   `valuation.py`, `financials.py`, `insider_history.py`, `indicators.py`,
   `site/static/js/`): the market page with sector rotation, the screener, and one chart page
   per stock from JSON written each night. Each stock page brings together risk (Student-t VaR,
   expected shortfall from the GARCH σ backtested out of sample, and bond sensitivity
   `beta_tbsp`), valuation (yields against GPW sector peers from the exchange's daily
   indicators and the last ESEF report, a reverse DCF, Piotroski's F-score, Altman's Z),
   multi-year annual and quarterly financial history with YoY growth and sparklines
   (`financials.py`), direct sector peer comparisons, and a 12-month insider activity summary
   (`insider_history.py`, excluding foreign-currency filings from PLN totals). The screener
   adds sector filtering, collapsible numeric range filters, pagination, and full filtered CSV
   export; each preset is tested as a chart setup with the event study. Charts use TradingView's
   Lightweight Charts (vendored) with benchmark comparison (WIG or sector index), dividend and
   results calendar markers, saved preferences, and a dark/light theme that respects the OS
   preference. Indicators are computed in Python and, for changed parameters, by the same
   formulas in the browser.
   **Calendar and shareholders** (`corp_calendar.py`, `ownership.py`): dividends (amount,
   record, ex- and payment dates), general meetings and announced report dates read from the
   reports, with a payout track record checked against the exchange's own ex-date adjustments;
   and the holders of 5 % or more, from threshold notices and general-meeting lists, with who
   bought and who sold. Each stock page shows its own.
6. **Publish** (`publish.py`, `pages.py`, `feeds.py`, `i18n.py`): bilingual Polish and English
   Jinja2 static site with zero third-party requests (no external fonts or trackers), inline SVG
   charts, plain-language summaries, the report's own text, the stock's price and liquidity,
   a glossary, `sitemap.xml`, `robots.txt`, custom `404.html`, Atom feeds (`feed.xml`), an
   iCalendar subscription (`calendar.ics`), and a Telegram digest via the Bot API. Event pages
   link to the company on XTB only when XTB's page shows the same ISIN (`xtb.py`). Each stock's
   icon is XTB's logo for its exchange code or the company website's own icon, kept on the data
   branch and served from the site (`logos.py`).
7. **Commit**: new partitions to the `data` branch, digest archive to `main`.

## Results

Statistics and verdicts are rebuilt nightly from the full accumulated lake (starting from
2015 onward). Because sample sizes, walk-forward windows, and multiple-testing adjustments
change as new trading days and backfill months arrive, live results and per-signal verdicts
are published on the **Signals** page rather than frozen in this README.

Limitations that shape the results:

- **Insider trade details depend on portal copies.** The exchange serves the MAR Art. 19
  notification forms only behind bot protection, which Undercurrent does not get around.
  The forms are read from copies on parkiet.com, bankier.pl and biznesradar.pl instead; when
  none has a copy, side, volume and price come from the report text, if it states them.
- Insider-field accuracy is measured on hand-labelled real reports that were also used to
  develop the rules, so it is optimistic until a held-out set is labelled.

## Run it

Everything runs in GitHub Actions: `daily.yml` (weekdays, scheduled retries gated to run
once after the 18:30 Warsaw cut-off), `backfill.yml` (`start`/`end`, one month per job,
sequential; `gaps: true` re-runs only the sessions the lake lacks), `compact.yml` (monthly:
merges daily bronze partitions older than two months), `watchdog.yml` (weekday freshness
alert via Telegram), `ci.yml` (lint, format, `mypy --strict`, `pytest`, and dbt data tests
against the real lake), `probe.yml` (manual source reachability check and live news-portal
parser tests), `logos.yml` (weekly, Sunday: stock icons), `annual-reports.yml` (weekly,
Saturday: periodic reports' selected financial data from gpw.pl's own report pages, then
ESEF lines from Bankier as a supplement, reconciled against ESEF filings), and `esef.yml`
(ESEF annual reports, manual).

Locally (optional):

```bash
uv sync --all-groups
git worktree add data origin/data
uv run undercurrent --data-dir data run --date 2026-11-06 --no-wait-nc --no-publish
uv run undercurrent --data-dir data publish --date 2026-11-06 --no-send
uv run pytest
```

Secrets (GitHub Actions only): `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`.

## Design principles

- **Zero cost**: GitHub (Actions, Pages) and a Telegram bot. No service that needs a payment
  method.
- **Runs entirely in GitHub Actions**, including backfills and tests.
- **Deterministic rules**: classification and parsing are plain rules, no machine learning.
- **No secrets in git**: tokens live in GitHub Actions secrets only.
- **Exchange data first**: reports and prices come from gpw.pl and newconnect.pl. Insider
  notification forms come from copies on three financial portals. PDFs are read in memory;
  none is stored in git.
- **Polite scraping**: at most one request per second with jitter, an honest User-Agent,
  conditional requests and caching. Bot-protected endpoints are not bypassed.

Small stack on purpose: Python 3.12, uv, DuckDB, Parquet, dbt-duckdb, Polars, Jinja2. No Kafka,
Iceberg, orchestrator or cloud database.
