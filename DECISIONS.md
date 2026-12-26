# Decisions

Choices made where the specification was silent or ambiguous. Each one is the
simplest option that seemed reasonable; the "why" is given so it can be revisited.

## Product

| # | Decision | Why |
|---|---|---|
| 1 | The app is called **Pécule** (French for "nest egg"), with a hand-drawn ring logo. | Original name and mark, no existing brand imitated. |
| 2 | ~~"Hors dividendes" is written once on the dashboard, under "Gain total".~~ Superseded: Income counts in the gains, see 139 (GitHub issue #29). | It held for every gain of the page; repeating it at each one only added noise (GitHub issue #12). |
| 3 | ~~A free-text **broker** field exists on a purchase and is shown under the date.~~ Superseded: every purchase belongs to an **Envelope** ("Compte"), whose name is shown under the date; the broker is a property of the Envelope (GitHub issue #2). | FIFO, Sale limits and estimated costs all depend on the Envelope. |
| 4 | In edit mode, ISIN, exchange and currency are read-only. Name, type, ticker and the manual-price flag are editable and apply to the asset, hence to all its lots. | Changing the identity of an asset under existing lots would silently re-value them. |
| 5 | Adding a lot to an existing (ISIN, exchange) reuses the asset and updates its name, type, ticker and manual flag from the form. A different currency is refused with a message. | "Last write wins" is predictable; a currency mismatch would corrupt valuations. |
| 6 | An asset without listing (manual fund) has `exchange = ''`, not NULL. | SQLite treats NULLs as distinct, which would defeat `unique(isin, exchange)`. |
| 7 | Dates are typed as `jj/mm/aaaa` in a text field with an automatic mask; a button opens the browser's calendar. | `<input type="date">` follows the browser language and would show mm/dd/yyyy in an English browser. |
| 8 | Numbers are typed with a decimal comma or point ("1 234,56" and "1234.56" both work). | French UI, but brokers' statements use both. |
| 9 | The CSV export is comma-separated with ISO dates and decimal points. It holds what was typed, nothing computed: a Sale is a `type=sell` row with its Envelope and a positive quantity, and an empty `origin` (only a Lot has one). Every export can be imported again (#137, #180). | It is a machine-readable backup, not a report. |
| 10 | `python -m app.seed_demo` refuses to run on a database that already has transactions. | It must never pollute real data. |

## Prices and currencies

| # | Decision | Why |
|---|---|---|
| 11 | A pence-quoted listing is stored as currency **GBP** with `price_scale = 0.01`. The form shows it as "GBX". Unit price and fees are typed in **pounds**. | The specification applies `price_scale` to quotes only, so cost stays in the major unit. |
| 12 | `price_history.price` holds the raw quote (8250 for pence); scaling happens in `calc.py`. | Keeps the cache faithful to the provider. |
| 13 | When a quote arrives in the same currency but another unit than recorded, the asset's `price_scale` is corrected. When it arrives in another currency, the price is rejected and the asset flagged. | A listing typed by hand as "GBP" although quoted in pence would be wrong by a factor 100; a wrong currency cannot be repaired automatically. |
| 14 | A manual-price asset always has `price_scale = 1` and is never flagged stale by age. | The owner types its price in the major unit and decides when to update it. |
| 15 | An asset with no price at all is valued at its latest purchase price, with the "périmé" badge explaining so. | Totals stay meaningful; the alternative was to exclude it and understate the portfolio. |
| 16 | `fx_rates` has one extra column, `fetched_at`. | Needed to apply the 15-minute TTL to rates, as required for prices. |
| 17 | A rate looked up for a past purchase or Sale date is cached under that date. It is treated as "current" only if it was fetched on the day it is dated. | Otherwise an old rate fetched a minute ago for a form prefill would pass for today's rate. |
| 18 | The weekend rule is implemented twice: Frankfurter answers a Saturday with Friday's rate by itself (verified live), and the service also walks back day by day, up to 7 days, when a provider returns nothing. | The rule must hold for any provider, including the Yahoo fallback. |
| 19 | `fx_source` is `ecb`, `yahoo` or `mock` when the prefilled rate is kept, and `manual` as soon as the user edits it. | The specification names `ecb` and `manual`; the other two say which provider answered. |
| 20 | On-demand refreshes respect the TTL. The background task and the CLI ignore it. A ticker that just failed is not retried by the automatic page-load refresh, only by the button. | Avoids one timeout per page view for a dead ticker, while keeping a manual retry. |
| 21 | The reason of the last failed refresh is kept in memory, not in the database. | It only feeds a tooltip; no extra table for it. |
| 22 | "Today" (which cache row is today's, whether a purchase or Sale date is in the future) is taken in `DISPLAY_TIMEZONE`. Datetimes are stored as naive UTC. | SQLite has no time-zone type; one convention avoids off-by-one days around midnight. |
| 23 | `PRICE_PROVIDER=mock` also switches FX to the mock (and `demo` to the demo) unless `FX_PROVIDER` says otherwise. | "Mock" should mean fully offline. |

## Yahoo and Frankfurter (checked against the live services)

| # | Decision | Why |
|---|---|---|
| 24 | "Rechercher la cotation" searches by ISIN with `yfinance.Search`, then searches the long name of the result to find the same security on other exchanges. Name matches are flagged "ISIN à vérifier". | Yahoo returns a single listing per ISIN (the London USD line for an ETF held in Amsterdam). The name search finds the others but can also return an ADR. |
| 25 | If `yfinance.Search` raises or returns nothing, Yahoo's search endpoint is called with httpx. | Asked for as the fallback. |
| 26 | A quote is one `Ticker.history(period="5d")` call; price and currency are read from its metadata, key by key. | One request per ticker with our own timeout. Copying the metadata object whole would trigger a second, slow request. |
| 27 | yfinance is configured to raise errors instead of printing them. | So that the real cause reaches the tooltip. `raise_errors=` is deprecated in yfinance 1.8. |
| 28 | Quotes are fetched in parallel, 8 at a time. | With a 5 s timeout each, a sequential refresh of a slow provider would take minutes. |
| 29 | Frankfurter is called as `GET {base}/{date}?base=EUR&symbols=USD`. HTTP 404 means "no rate", anything else unexpected is an error that triggers the Yahoo fallback. | Matches the v1 API. |

## Calculations

| # | Decision | Why |
|---|---|---|
| 30 | Every FX split shows both EUR amounts that add up exactly (local gain converted at the purchase rate, plus the FX effect on the current value) and the factors of the specification in %. | The specification defines the split as percentages only; the KPI needs an amount that can be summed. |
| 31 | The portfolio "Effet de change total" in % is the FX amount divided by the value the portfolio would have at purchase rates. | Local performance cannot be summed across currencies, so the asset formula does not extend to the portfolio. The FX part of the Realized P/L of several Sales follows the same rule (#74). |
| 32 | A division by zero returns 0 instead of failing. | The form forbids zero quantities and prices; the calc layer must still never crash the page. |
| 33 | A `sell` transaction is a **Sale**: it consumes the oldest Lots of the same Asset in the same Envelope (FIFO). The allocation, what is left of each Lot and the Realized P/L are derived on every read, never stored. Details: #64 to #76. | See `docs/adr/0001-derived-fifo-allocation.md`. |

## Interface

| # | Decision | Why |
|---|---|---|
| 34 | ~~Both the € and the % value are rendered; a "€ / %" toggle shows one. Same for the FX split, behind an "Effet de change" switch.~~ Superseded: both toggles are gone. A gain always shows € and % side by side, with one arrow for the two; "Gain total" shows € only, because its % ("Performance totale") has another base than the coming Period performance. The FX split is always on the page of the Asset (#118), and under the P/L of each foreign Lot and Sale (GitHub issues #11 and #12). | Two controls less, and nothing to switch to see a figure. |
| 35 | The expanded row is the one of the selected Asset (#78); only "Modifier le prix actuel" opens another one, until the next selection (#81). "Plus de chiffres" is remembered in memory only: it survives a redraw of the dashboard, not a page reload. | One state instead of two; "collapsed by default". |
| 36 | Column sorting is done in the browser and survives a refresh of the table. It covers the columns left: name, value, Period gain (of the chosen Period) and Unrealized P/L in €. | Optional feature, kept small. What moved into the expanded row (quantity, PRU, costs) and the P/L in % can no longer be sorted by. |
| 37 | The donut shows at most 6 named slices and folds the rest into a grey "Autres". Slice colours follow a fixed order. | With this palette, 6 is the largest count whose neighbouring colours stay distinguishable for colour-blind readers (checked with a contrast and colour-vision validator), including the first and last slice, which touch. |
| 38 | The table next to the donut is the legend and the accessible equivalent of the chart. Two Assets with the same name get their ticker appended, there and in the positions table. | Colour alone must not carry identity, and a closed row no longer shows the ISIN and the ticker. |
| 39 | Gains and losses always carry a sign and an arrow (one arrow for a € and % pair, #34). A value that rounds to 0,00 is neutral. | Never colour-only; no red "−0,00 €". |
| 40 | Loading skeletons are used where content is fetched on demand (listing search, FX rate). During a refresh the dashboard keeps its figures, dimmed. | Replacing existing figures by placeholders would make the page jump. |
| 41 | Below 760 px each Position and each Sale becomes a card. Up to 1400 px for Lots and 1240 px for Sales and "Positions par compte", they become grids of labelled values; the positions table has few enough columns to stay a table. Nothing scrolls sideways, except the Envelope bar, #113 and #143. | A Lot has nine columns: too many next to the sidebar. |

## Technical

| # | Decision | Why |
|---|---|---|
| 42 | Endpoints, SQLAlchemy and providers are synchronous. FastAPI runs them in its thread pool; the background task runs in a worker thread. | yfinance is synchronous, and sync code is easier to read and debug. |
| 43 | Extra packages beyond the listed stack: uvicorn, jinja2, python-multipart (forms), pydantic-settings (.env), tzdata (time zones on Windows). | Each is the standard companion of the listed stack. |
| 44 | `create_app(settings)` builds the app; `app = create_app()` at module level serves `uvicorn app.main:app`. Engine, providers and templates live on `app.state`. | Tests build an isolated app on a temporary database without globals. |
| 45 | Two guards replace authentication: requests with an unknown `Host` header are refused, and so are writes whose `Origin` is another site. | A no-login app on localhost is otherwise exposed to DNS rebinding and cross-site form posts from any web page the owner visits. |
| 46 | CDN scripts are pinned to exact versions with Subresource Integrity hashes. | A changed file on the CDN is refused by the browser. |
| 47 | The property test uses `random` with a fixed seed, not Hypothesis. | No extra dependency; failures are reproducible. |
| 48 | `python -m app.smoke_live` was added. | A one-command check of the unofficial Yahoo integration. |
| 49 | Migrations run inside `init_db`, at start-up, in one SQLite transaction opened explicitly (DDL included). Version 2 rebuilds `transactions` to make `envelope_id` NOT NULL, turns each distinct broker into a CTO Envelope and puts lots without broker in "Compte par défaut". It is refused, and nothing changes, if the number of copied purchases differs from the original. | pysqlite does not open a transaction before DDL by itself; without it, a failure halfway would leave a half-migrated file. |
| 50 | A database always holds at least one Envelope: "Compte par défaut" (CTO) is created when none exists, and the last Envelope cannot be deleted. | The first purchase must be possible without visiting Paramètres. |
| 51 | An Envelope's opening date is optional. When set, a purchase dated before it is refused, and so is an opening date later than one of its purchases. | Migrated and default envelopes have no known opening date; the oldest purchase stands in for it. |
| 52 | Envelope names are unique. | The CSV export and the purchase form identify an Envelope by its name. |
| 53 | ~~"Par actif / Par compte": both tables are rendered, CSS shows the chosen one, the choice is saved in localStorage.~~ Superseded by the selection (#78): the page of an Envelope shows what its subtotals said. The "Par compte" donut tab is gone too: the Envelope bar gives the values, and the share of the portfolio is under the "Valeur totale" of an Envelope (GitHub issue #13). | One control for the whole page instead of a switch per table. |
| 54 | Default exit tax per Envelope type, as of 21/11/2026: CTO 31.4 % (single rate); PEA and PEA-PME 31.4 % before 5 years, 18.6 % after; assurance-vie 30.0 % before 8 years, 24.7 % after; PER none. That is the 12.8 % PFU plus 18.6 % social charges, which stay at 17.2 % on assurance-vie; 7.5 % income tax on assurance-vie after 8 years. Sources (service-public.gouv.fr): F2329 (social charges 2026, checked 30/06/2026), F22449 and F2385 (PEA, PEA-PME), F22414 and F15274 (assurance-vie). The PEA rate after 5 years is the general 18.6 % of F2329: no page names it explicitly. Fees have no default. | Rates change (they did in 2026) and contracts differ: defaults are only suggestions, labelled "valeurs indicatives", and every value stays editable. Allowances (4 600 / 9 200 €), the 150 000 € premium threshold and the progressive-scale option are ignored, so the tax is an upper bound as long as nothing was sold (#75). |
| 55 | A fee left empty is no fee; an exit tax left empty is unknown, not zero ("—"); a total that includes it keeps the known part as a lower bound (#56). The exit tax is empty, a single rate, or a rate before + a threshold in whole years (1 to 30) + a rate after; the rate after applies from the anniversary of the effective opening date (28 February for an Envelope opened on 29 February). "Réappliquer les valeurs par défaut" sends the form as typed and shows it again with the exit tax of the type picked in it; it saves nothing, and fees stay (defaults have none). On a new purchase of a known Asset, an empty "Frais courants" keeps the stored value; emptying it when editing a purchase clears it. | A 0 € tax would read as "no tax", which no French Envelope has. |
| 56 | Estimated costs are shown, never subtracted from the P/L: "Coût annuel" and "Coût de sortie" in the expanded row of every Position and Consolidated position and a "Coûts estimés" card for the whole selection, with the breakdown of both in tooltips. An exit cost whose tax is unknown shows "—"; a total that misses some Envelope's tax shows the known part as a lower bound, "≥ X €", and its tooltip names those Envelopes. Lot sub-rows have no cost: costs belong to a Position. | An unknown tax is never negative, so the known part is a true lower bound; "—" everywhere would hide what is known. |
| 57 | On a new purchase or Sale, fees are suggested from the Envelope: max(order fee % x amount, minimum), plus entry fee % x amount on a purchase only, the € minimum converted at the FX rate of the form. Recomputed when quantity, price, rate, currency or Envelope change, until the user types in the field or clears it, which a validation error does not forget; never on an edited purchase or Sale. | The schedule is known; typing it again for every order invites mistakes. |
| 58 | Before migrating an existing database, `init_db` copies it to `backups/` next to it (`portfolio-v3-<date>-<time>.db`), then checks its integrity and the row count of every table. If anything is wrong, it does not migrate and the app does not start. The write lock is taken before the copy. Backups are never deleted. | A migration runs by itself at start-up: nobody would think of making a copy first. |
| 59 | A Lot has an Origin (standard, ESPP, RSU, DRIP) and an optional Market price. ESPP requires it; an RSU shows a single price, stored as both the Purchase price and the Market price; empty means "same as the Purchase price", hence no Discount gain. Schema 4 leaves it empty on existing Lots. | Inventing a market price for old Lots would be false data. |
| 60 | The ESPP discount (%) belongs to the Asset and is shown only on an ESPP purchase. It suggests the Market price, price paid / (1 - discount), until the user types one. Each Lot stores its own Market price. | One employer, one plan; changing the percentage must not rewrite past Lots. |
| 61 | The Discount gain is shown on the page of the Asset ("Gain de décote") and under the P/L of Lots, subtotals by origin and the "Plus-value latente" card ("dont décote"), in EUR at the purchase rate, and only when it is not zero. It is never added to the P/L. It covers the open quantity; the discount on the quantity sold is part of the Realized P/L, and is not shown apart. | The P/L is measured from the Purchase price: it already contains the discount. |
| 62 | The Latent exit tax leaves out the (positive) Discount gain of ESPP Lots, on the open quantity. A standard or DRIP Lot bought under the market gets no such treatment. | The ESPP discount is taxed as income at the purchase; taxing it again would overstate the Exit cost. Still an estimate, not a tax computation. |
| 63 | The origin filter (`/?origin=espp`) sits in the "Filtrer" menu, whose button names the active origin. It combines with the selection (#78): it reduces the positions table and adds a "Total filtré"; KPIs, donuts, "Vendre" and "Ventes" keep describing the whole selection (#71), and costs show "—". | Costs belong to a whole Position: sharing them by origin would look more precise than it is. |

## Selling

| # | Decision | Why |
|---|---|---|
| 64 | Sales live in `transactions` with `type='sell'` and a positive quantity. A Sale belongs to the Envelope of the Position it is sold from. On the same day purchases count before Sales; other ties follow the order of entry, and an edited row keeps its place. | The schema already allowed it: no migration. |
| 65 | The purchase fees of a Lot sold in part, and the fees of a Sale over several Lots, are shared by quantity. A Sale has its own FX rate; its cost stays at the rate of each purchase, so the Realized P/L has the same FX split as the Unrealized P/L. | Nothing is lost or counted twice between what is sold and what is left. |
| 66 | A Sale cannot exceed the Open quantity at its own date, nor be dated in the future. Every add, edit, move or delete of a Lot or a Sale is first simulated on the history of the Envelopes it touches, and refused if a Sale would then exceed it; the message names the first one. Everything else is allowed, including a new price, fee or FX rate on a sold Lot. | Never a short position; the rest is only a correction, and the Realized P/L rewrites itself. |
| 67 | Quantities closer than 1e-8 are the same: 0.1 + 0.2 bought is 0.3 sold. | Floats differ in the last digits; 8 decimals is the precision of the forms. |
| 68 | Should a Sale above the Open quantity exist anyway (inserted by hand), only the quantity held counts as sold, with its share of the proceeds. | The page must not crash, nor show a profit on shares never bought. |
| 69 | The Asset and the Envelope of a Sale are read-only: to change them, delete it and enter it again. | It would be another Sale, on another history. |
| 70 | A Closed position leaves the table, the donuts, the costs and the price refresh; its Sales stay listed and count in the KPIs. ~~A Lot sold in full cannot be reached in the interface.~~ Superseded by #116: it is on the page of its Asset. "Votre portefeuille est vide" means no transaction at all. | The dashboard is about what is held. |
| 71 | "Vendre" and "Ventes" ignore the origin filter: the menu of Envelopes gives whole Open quantities, and every Sale stays listed. | FIFO ignores the Origin, so a Sale has none. |
| 72 | "Ventes" lists the most recent Sale first. The Envelope bar shows the largest Envelope first, then those with only Closed positions or only Income, by name, at 0,00 €. | An emptied Envelope stays selectable, for its Sales and its Realized P/L. |
| 73 | In the Sale form, "Position ouverte" and "Tout vendre" give the Open quantity at the date typed, leaving out the Sale being edited. The unit price starts empty. | That is the limit the Sale is checked against. The price is the one on the broker's statement, not today's quote. |
| 74 | "Investi" covers the open quantity only. "Plus-value réalisée" and "Performance totale" appear with the first Sale. The realized % is measured on the cost of what was sold, the total % on the cost of everything ever bought, the realized FX % as in #31. With a foreign Sale, the card shows the FX part. | Before any Sale, the two cards would repeat the others or show zero. |
| 75 | Estimated costs cover the open quantity, and the Latent exit tax ignores the Realized P/L. Once a Sale exists, its tooltip says so and no longer calls the tax an upper bound. | An Envelope taxed only at exit (PEA, assurance-vie) will also owe tax on gains already realized. |
| 76 | Three key figures show at once, "Valeur totale", the Period gain and "Gain total"; the others wait behind "Plus de chiffres". Those are three to six cards: their number of columns depends on the width and on how many there are, so that they fill their rows. | With automatic columns, a card could sit alone on its row. |
| 77 | The actions of a Position are in one "⋯" menu, a native popover holding ordinary links and buttons (no `role="menu"`). With several Envelopes, "Vendre" is a list of them in that same menu. ~~Each Lot keeps its own edit and delete buttons in the expanded row.~~ Superseded by #118: they are on the page of the Asset. | The browser gives Escape, the return of the focus and the expanded state for free; `role="menu"` would need arrow keys. |

## Selection

| # | Decision | Why |
|---|---|---|
| 78 | One selection drives the page, Tous › Compte › Actif, and lives in the address with the origin filter: `/?envelope=2&asset=1&origin=rsu`. Every redraw reads it from there. `/` is "Tous", and nothing is saved. An Envelope without transaction, or an Asset without open Position there, falls back one level. | Opening the app starts at "Tous", while a refresh, a deletion or a new manual price keeps the selection. |
| 79 | With an Asset selected, the key figures and "Ventes" are about that Asset. The positions table and "Répartition" stay at the level above. | The table is where one switches to another Asset, and the allocation of a single Asset would always be 100 %. |
| 80 | From "Tous", the Sales of an Asset include those of its Closed positions in other Envelopes. | Otherwise its Total gain would miss what was realized there. For an Asset still held somewhere, "Tous" is then the sum of its Envelopes. |
| 81 | A click anywhere on a row works like its chevron. A click on the selected row collapses it and goes back up one level. "Modifier le prix actuel" opens a row without selecting it, and it stays open once the price is saved. | Selected and expanded are one state; typing a price is not a reason to change what the page is about. |
| 82 | A redraw keeps the clicked control at the same height on screen, and the Envelope bar scrolled where it was. When a refresh answers after something else was selected, or while that is still being asked for, its answer is dropped and the current selection is asked for again. | The row expanded before may collapse above the pointer. A refresh from Yahoo takes seconds: it would silently undo the selection. |

## History

| # | Decision | Why |
|---|---|---|
| 83 | Past closes and rates go into `price_history` and `fx_rates`, with a `source` ending in `-history`. The current price and rate ignore these rows, even when they are newer than the last live one. | No new table, hence no migration. "Dernier cours" and "périmé" behave as before, whatever the backfill did. |
| 84 | What is missing is worked out from the stored rows, never recorded. A fetch always runs from the first missing day to yesterday, so everything up to the last backfilled day is known to have been asked for. The days asked for in vain (holidays, a security Yahoo knows only since later) are remembered in memory: a restart asks once more. | The only thing a table would add is that one request. |
| 85 | Stored: every close of the last 3 months, before that the last of each week and of each year, the first one, and those of the days with a purchase or a Sale. Points that leave the 3 months are not deleted. | Without the close of the day itself, a purchase in mid-week would look like a gain or a loss until the Friday. |
| 86 | The browser asks for the backfill (`POST /history`) once the page is displayed; the background task and the cron command run it too. After a failure it waits `PRICE_TTL_MINUTES`, or the "Actualiser" button. | The page never waits for it, and no job queue is needed. |
| 87 | When the quoted unit of an Asset changes (pence or pounds), its stored prices are converted. When its ticker changes, its backfilled closes are dropped and fetched again. A history in another currency than the Asset is refused. | A curve reads all the rows with the Asset's one `price_scale`; one row in another unit would be a spike of 100 times. |
| 88 | On a curve, a close or a rate holds until the next one. An Asset without quotes (manual price, unknown to Yahoo, or before its first close) is worth the straight line between its known prices: purchases (Market price, otherwise Purchase price), Sales, typed prices. "Historique estimé" shows as soon as one such Asset, or a missing FX rate, is part of the Period displayed. | An Asset sold in 2022 should not cast doubt on this year's curve. |
| 89 | The last point uses the price and the rate the page shows today, however old, not the last backfilled close. | It must equal "Valeur totale", and what it gives as the gain "Gain total" (with the Income since #139). For the same reason, the page receives the amounts unrounded: rounded twice, one on half a cent showed another cent. |
| 90 | Purchases and Sales count from the end of their own day, and the day before each one is a point of the curve too. YTD starts from the last close of the previous year. | A purchase is then a step on both lines, not a slope over a week. |
| 91 | The whole curve of the selection is in the page (weekly points, then daily) and the browser cuts out the Period, saved in localStorage. An unknown saved Period falls back to YTD. | Changing the Period is instant and works offline; ten years are about 600 points. |
| 92 | While a history is fetched for the first time, the chart says so and draws nothing; for a few missing days, the curve stays and a line of text says it is loading. Then the chart is asked for again, with the Period gains (#102), not the dashboard. | A curve of estimates replaced seconds later would mislead; redrawing everything would close what the user opened meanwhile. |
| 93 | The text equivalent is a sentence on the chart and a table, "Voir les chiffres", of up to 13 dates evenly spread over the Period. The vertical axis does not start at zero, except with "Détailler" (#110). | Every point would be hundreds of rows. The two lines are read against each other; from zero, a year would look flat. |
| 94 | Dates are placed on a plain number axis of Chart.js, with ticks computed in `app.js`. | Its time axis needs one more library. |
| 95 | A failed request (price, rate or history) is tried once more after 1.5 s, at most 4 at a time, before it counts as a failure. A history may take 20 s instead of `HTTP_TIMEOUT_SECONDS`. | Yahoo fails now and then under several requests at once, and yfinance never retries. It also covers "database is locked", which yfinance raises when its brand-new cache is opened by several threads. |
| 96 | When the page is about to refresh today's prices, the past ones are asked for only once that answer is there. When some cannot be fetched, the chart names them with a "Réessayer" button. | Up to 16 requests at once made failures likelier. "Historique estimé" alone did not say that trying again could help. |

## Period gain

| # | Decision | Why |
|---|---|---|
| 97 | A purchase or a Sale counts from the end of its own day (#90). A first purchase inside the Period opens it, fees included. | Same convention as the curve. An Asset bought today has a percentage at once. |
| 98 | A Period performance is the gain divided by the value at the start plus everything bought since, fees counted. It replaces the average capital over the Period (Modified Dietz). | Since purchase, it is "Performance totale" and can be checked from the amounts on screen. The average capital of someone who bought regularly is far below what they put in, so its percentage was far above the gain they could see; it also soared after a large Sale (1 000 € sold for 1 020 € on 10 January showed about +236 % in late December). The price: the time the money was there no longer counts, and the proceeds of a Sale used to buy again count twice. |
| 99 | A price estimated for lack of quotes (#88) uses the purchases and Sales of the Asset in every Envelope, whatever is selected. | Otherwise the same fund had two past values, and the gains of the Envelopes did not add up to the one of "Tous". |
| 100 | The starting value is the one of the curve on that day. For an Asset with quotes, it is the last stored close, up to a week old beyond 3 months (#85). For one without quotes, it is on the straight line between its known prices (#88), not the last typed price. | The curve and the key figure must agree. With the last typed price, a year without typing any would put the whole gain in the week when one is typed. |
| 101 | The seven Periods are all in the page, computed by the server, and the browser shows the chosen one. | Like the curve (#91): changing the Period is instant, and the maths stays on the server (#167). |
| 102 | While a history is fetched for the first time, the gains that need it show "…". The answer then replaces the key figure, the cells and the percentages of the Envelope bar, with the chart, and nothing else. Selecting something else cancels it. | Same reasons as #92. An answer about the previous selection would show its gains under the new one. |
| 103 | The gain of a row is the one its selection shows: from "Tous", it includes what the Asset gained in the Envelopes where its Position is now closed. A row reduced to one origin, and "Total filtré", have none. | Consistent with #80. Sales ignore the Origin (#71), so what an origin gained over a Period is unknown. |
| 104 | The key figure says "historique estimé" when the starting value is estimated (#88); the rows and the bar do not. | The chart explains it; repeated on every line, it would be noise. |
| 105 | Each point of the "Performance" curve is the Period performance from the start of the Period to that day. With a first purchase inside the Period, the curve starts from 0 % the day before it. Days with nothing held nor bought since the start leave a gap; when there are no others, a sentence says so. | The last point is then the key figure by construction. The fees of the first purchase already count on its evening: starting there would not be 0 %. |
| 106 | The card is titled "Évolution", and the last view chosen is saved in localStorage, like the Period. | "Valeur dans le temps" named one view only. |
| 167 | `app/gains.py` alone works out the gains over time, the Total gain included: it is the gain "Depuis l'achat". It receives the holdings and all their Income, applies docs/adr/0002 itself, and adds the days a Period gain needs: `curves.py` only suggests days to draw. | Callers had to pass the linked Lots, the Income so far and the right days. Forgetting one gave a wrong gain without any error. |

## Share splits

| # | Decision | Why |
|---|---|---|
| 164 | The splits published by Yahoo, bonus shares included, are stored in `share_splits`. The stored closes stay as received; a past price is put in the unit of the quantities when it is read (`app/splits.py`). | Yahoo divides every close before a split. With bonus shares paid in cash, the quantity never changes: the starting value of a Period was too low, and the Compensation then counted the same gain twice. |
| 165 | Whether the purchases were corrected after a split is worked out from the prices typed with them: split by split, they were corrected if that brings the closes clearly nearer to them. Without a close that day (weekend, holiday), the last one is used. A ratio up to 1.05 is never judged; nor is one below 2 from an ESPP or DRIP Lot without its Market price. In doubt, the purchases count as left alone. | Both ways are legitimate: correcting the purchases, or entering the new shares at 0 €. Asking would be one more field to fill in and to forget. A discount, or the price moves of a day, look like a few bonus shares, never like a split in two; and bonus shares are entered at 0 €, not by correcting the purchases. |
| 166 | The splits are asked for once a day and after a restart, with the past prices. A failure keeps the known ones and is shown like a missing history. | Same rule as #84: only the memory of having asked is lost. |

## Net contributions and breakdown

| # | Decision | Why |
|---|---|---|
| 107 | "Versements" shows the Net contributions since the first purchase, as in "Valeur" and in the same colour, not only those of the Period; its tooltip and its table add what was put in since the start of the Period. It starts from zero the day before a first purchase. | Two curves with the same name must have the same values. |
| 108 | "Détailler" names the five largest by current value; "Autres (n)" holds the rest and, whatever their number, everything without an open Position any more: Assets sold, or emptied Envelopes. There is no button when it would show a single curve. | GitHub issue #16. What is sold is worth nothing today, so it has no rank. A single curve would be the total again. |
| 109 | The parts have the colours of "Par actif"; Envelopes, which "Répartition" does not show, take the same colours in the order of the bar. Each curve also has a number, written on it (several times where there is room) and in the legend. All the lines are solid. | Laid over each other, these colours fail the colour-vision check of #37, which only covers neighbours: the numbers tell them apart. Different dashes were tried, and made the chart harder to read. |
| 110 | In "Valeur" and "Versements", a negative part is stacked down from zero, the others up from zero. The line of the total is their sum. The axis then starts at zero, unlike #93. | Stacked on the others, a negative part would hide them, and no area could be read. |
| 111 | In "Performance", a part starts from 0 % the day before its own first purchase, not that of the selection, and ends on the percentage of its row or of its Envelope. "Autres" is one group: its gains together over its own purchases. | The curve and the key figure must agree (#105). An average of percentages would ignore the amounts. |
| 112 | The parts are in the page with the curve, computed by the server. "Détailler" stays on during a refresh of the same selection and when the origin filter changes; it is not saved. | Same reasons as #91 and #101. The filter does not change the chart. |
| 113 | With "Détailler", the table of "Voir les chiffres" has one column per curve and scrolls sideways on a phone, its dates staying in place. | An exception to #41: eight columns do not fit, and it is the text equivalent of the chart. |

## Page of an Asset

| # | Decision | Why |
|---|---|---|
| 114 | The page is `/assets/<id>`, "Fiche". Its key figures and its chart are those of `/?asset=<id>`: same computation, same templates. It always covers every Envelope, wherever it was opened from. | GitHub issue #17: the figures must be equal. One address per Asset; "Positions par compte" gives the part of each Envelope. |
| 115 | An Asset sold in full has a page too, reached from its rows in "Ventes", but still cannot be selected on the dashboard (#78). Its value is 0,00 € and its key figures say "Position soldée". | The dashboard has no row to select it from. |
| 116 | "Achats" lists every Lot with its quantity bought and what is left. Cost, value and P/L are about what is left, "—" on a Lot sold in full; so are the subtotals by Origin, which add up to the key figures. What a Lot earned once sold is in the P/L of the Sales. | A Sale spans several Lots: showing its P/L twice would invite adding it up twice. |
| 117 | "Positions par compte" also lists the Envelopes where the Position is closed, last, with their Period gain. | The Period gain from "Tous" includes them (#103): the column adds up to the key figure. |
| 118 | The expanded row keeps the quantity, the PRU, the last price, the costs and a link to the page. The "⋯" menu keeps its entries, with "Ouvrir la fiche" first; typing a manual price still works in the row. | GitHub issue #17. Everything removed from the row was first checked to be on the page. One difference: with an Envelope selected, the row had subtotals by Origin of that Envelope; those of the page cover them all, and "Filtrer" gives the others, without their FX split. |
| 119 | A form opened from the page carries `from_asset=<id>` and goes back there once saved or cancelled; opened from the dashboard, it goes back to "/" as before. A new purchase typed for another Asset leads to the page of that one. | An id rather than an address: nothing can make a form lead to another site. |
| 120 | Deleting the last transaction of an Asset from its page leads to the dashboard, and the confirmation says so beforehand. | Its page no longer exists. The Asset stays known for the purchase form, as before. |
| 121 | An unknown or malformed Asset, or one without any transaction, gives a 404 page with a link back to the dashboard. | An old bookmark or a link from another tab should not end on raw JSON. |

## Private mode

| # | Decision | Why |
|---|---|---|
| 122 | "Mode privé" (the eye in the top bar) hides every amount and every quantity, tooltips and confirmations included. Prices per share (last price, purchase price, PRU), percentages, dates and FX rates stay. | A quantity times a public price is an amount. A price per share says nothing of what is held. |
| 123 | An amount shown with its percentage leaves the percentage alone; any other becomes "•••", without a substitute such as a share of the portfolio. A hidden gain keeps its arrow and colour. | A column always means the same thing. The percentages already tell a gain from a loss. This is not the "€ / %" toggle back (#34): it hides, it does not choose a unit. |
| 124 | The "Valeur" and "Versements" curves stay, without figures on the axis; their amounts are "•••" in the tooltip, the legend and "Voir les chiffres". | Their shape without a scale does not give the amounts. |
| 125 | It protects from a glance or a screenshot, not from someone using the computer: the data of the charts is still in the page. The forms, Paramètres and the CSV export hide nothing. | One cannot type a hidden amount, and opening them is deliberate. |
| 126 | The choice is a cookie, not localStorage: the server writes "•••" itself, in the `money` and `qty` filters; the `price` filter, for prices per share, never hides. The server renews the cookie at each page. | No amount shows for an instant at load, and a new figure is hidden unless one decides otherwise. Safari drops a cookie set by a script after 7 days. |
| 127 | Switching loads the page again, except on a form, which keeps what was typed. A page shown again (another tab, "Back") checks the choice first. "Plus de chiffres" and "Détailler" close (#35, #112). | A redraw could be overtaken by a refresh asked for before the switch, with its amounts. |

## Income

| # | Decision | Why |
|---|---|---|
| 128 | Income is imported from Paramètres, and from the "Revenus" section once it exists. The sidebar has no entry for it; "Dividendes" (#154) also leads to it. | Importing is rare; the section only exists when there is Income. |
| 129 | The preview writes nothing and asks for no FX rate. The file travels in the page, and "Importer" works everything out again: if the result differs from what was shown, the new preview is shown instead. | Nothing to store or clean up on the server, and nobody imports rows they have not seen. |
| 130 | An import is all or nothing for the rows it announces: one missing FX rate and nothing is saved. An invalid row, by contrast, is left out from the preview on. | A half-done import is hard to check. An invalid row is known beforehand. |
| 131 | Two rows are the same Income with the same Envelope, date, type, ISIN (or title without one), currency and net. Those already in the database are counted, not just looked for: accepting a duplicate once is enough. | GitHub issue #28: importing the same file again must add nothing, accepted duplicates included. |
| 132 | An Income is attached to an Asset only if its ISIN has a purchase in the same Envelope; otherwise it is saved without one, and attached with the first purchase entered later. With several listings, the preview asks. | An ISIN alone does not say which listing is held. |
| 133 | A Reinvested dividend is attached to an existing DRIP Lot of the same Asset and Envelope, at most 7 days and 1 % of the quantity apart; "Créer un autre achat" declines. Otherwise it creates its Lot, without fees, at the price of the file converted into the currency of the Asset. | A Lot already typed by hand would count twice. |
| 134 | A linked Lot is read-only except for its quantity: the new one is typed, and the price follows at constant total cost. | It covers a stock split without letting the Lot and its Income disagree. |
| 135 | Deleting the Income deletes the Lot it created, and only detaches one typed by hand. A linked Lot has no delete button. A deletion that would leave a Sale without shares is refused. | One place to undo an import, and nothing typed by hand disappears with it. |
| 136 | ~~Until the gains include Income, "Revenus" says "non compris dans les gains", and the Lot of a Reinvested dividend counts in the Net contributions like a DRIP Lot typed by hand.~~ Superseded by 139 (GitHub issue #29). | Changing one without the other would have made the gains wrong. |
| 137 | The export of the Income has the columns of the import. The shares and the price of a Reinvested dividend come from its Lot. | It can be imported again, here (0 rows) or in an empty copy. After a split, it holds the corrected quantity. |
| 138 | The dividends demo has its own database, script and providers, and a frozen date accepted only with them. It ignores the environment and never overwrites. Its past prices are flat. | The expected figures depend on the date, and a frozen date on real data would be wrong without anyone noticing. |
| 139 | The gains include Income as docs/adr/0002 says. The part "reinvested" is the cost of the linked Lot on its own date, not the net amount on the payment date. | An attached Lot may differ by a few cents and a few days from its Income. This way the Total gain, the Period gain since the first purchase and the last point of the chart are equal to the cent. |
| 140 | Income paid before the first purchase of the selection counts in "Depuis l'achat", and in the other Periods that contain its payment date. The chart still starts at the first purchase. | Interest can come first. Leaving it out would break the equality above; before it, there is nothing to draw. |
| 141 | An Envelope that only has Income has Period gains in EUR, but no percentage and no chart. "Performance totale" shows "—" when nothing was bought. | Its Total gain is not zero, so "Gain YTD: 0 €" would be wrong; there is no capital to compare it with. |
| 142 | "Performance totale" shows as soon as there is a Sale or some Income. | Without either, it repeats the unrealized P/L. |
| 143 | "Dont revenus" is in the tooltip of the "Valeur" view and in its table, and only when there is Income. On a phone, that table then scrolls sideways like the one of #113. | That view is the one read as a gap between two lines. Its five columns of amounts do not fit in 390 px. |

## Expected dividends

| # | Decision | Why |
|---|---|---|
| 144 | `dividend_events` holds what the provider publishes and nothing else, rewritten at each refresh. The plan, the quantities, what is settled and the statuses are derived on every read (`app/dividends.py`). | GitHub issue #30, and the reasons of docs/adr/0001: a Lot or an Income edited later cannot leave a stale status. |
| 145 | The past dividends and the announcement are two requests. When only the announcement cannot be fetched, the past is updated and the known announcement stays; when Yahoo answers that there is none, it is removed. | Yahoo's calendar is the more fragile of the two, and has nothing for the ETFs tried. "Unknown" is not "withdrawn". |
| 146 | The amounts are in the currency of the quote, in pounds for a quote in pence, unless Yahoo states another one for a dividend. The rate of that currency is then fetched with the dividends. | yfinance passes on such a currency when Yahoo gives one: ignoring it would convert the amount wrongly. |
| 147 | The payment date of an announcement is kept once the dividend is past, and ignored when it is before the Ex-dividend date. | The past dividends have no payment date; Yahoo's calendar can still show the payment of the dividend before. |
| 148 | An Ex-dividend date and a projection are paired closest first. A monthly payer that Yahoo has known for exactly 12 months therefore misses a month: 10 June, without a projection of its own, replaces the one of 10 July, 30 days away. | A date never takes the projection that another one matches better. The gap closes by itself with the 13th dividend. |
| 149 | A payment only settles an Ex-dividend date on which the Position was held the day before. | After selling, a late payment belongs to the last dividend one was entitled to, not to the next one of the company. |
| 150 | A dividend whose amount or FX rate is unknown stays listed, without an amount in EUR, and is left out of the totals. | A new payer can announce a date before any amount exists. Zero would be wrong. |
| 151 | A failed dividend request is counted by `python -m app.refresh`, but does not change its exit code, like a missing history. | What was stored stays in use; an Asset without Yahoo data would otherwise fail every night. A missing current rate does count (exit code 1), as for the prices. |
| 152 | An Asset whose price is typed by hand is not asked for and expects nothing, even with a ticker. | Its ticker is not trusted for the price either. |
| 153 | A cancellation, like any payment, goes to the closest earlier Ex-dividend date. One that arrives after the next Ex-dividend date is therefore charged to that one. | Nothing in the file says which payment is cancelled. |

## "Dividendes" page

| # | Decision | Why |
|---|---|---|
| 154 | The page is `/dividendes`, second in the navigation. Its four key figures always cover everything; the filters are those of the history and its chart, and live in the address. | GitHub issue #31. A figure that says "au total" must not depend on a menu further down. |
| 155 | "En attente" comes before the plan. | It is short, already late, and may call for an action: importing a file or asking the broker. |
| 156 | A month of the plan is that of the Ex-dividend date, even when the payment date is known. Months without anything are left out of the detail; the chart shows them (#164). | The payment date is rarely known: mixing both would put two dividends of the same kind under different rules. |
| 157 | "Estimé" is under the amount per share, the status is about the date alone ("Date confirmée", "Date estimée"). | A confirmed date does not make the amount certain (GLOSSARY.md), and the amount per share stays visible in Private mode. |
| 158 | A row without an amount in EUR (#150) shows "—", and the totals say how many they leave out. A month without any amount shows "—". The Position still counts in the cost of the yield. | The rule is "at least one row in the plan". The yield is then understated, and the note says why. |
| 159 | The chart has one bar per year, years without Income included. The six Envelopes that received the most have a colour each, in that order; "Autres (n)" holds the rest. A filter never changes a colour. | Same palette and limit as "Répartition" (#37). A missing year would look like continuous Income. |
| 160 | The history has no delete button. | Deleting an Income may delete a Lot: it stays beside the gains it changes, on the dashboard and on the page of the Asset. |
| 161 | A refresh is due per Asset, 24 hours after its last request. The time of a request that failed, or that found nothing, is in memory only. | An Asset for which Yahoo has nothing would otherwise be asked for at each opening. A restart asks once more, as for the histories. |
| 162 | After a failure, an Asset or a rate is asked for again when the page is opened `PRICE_TTL_MINUTES` later, or at once with "Réessayer" or "Actualiser". | Same rule as the prices. A rate that is not of today is due too: the plan is said to be at the rate of the day. |
| 163 | The refresh replaces the key figures, "En attente" and the plan, never the history. | Yahoo never creates Income. A filter chosen meanwhile is not lost. |
| 164 | The plan opens as a chart, one bar per month, "Rien" when nothing is expected. "Afficher le détail" shows the table, closed by default; the choice is in memory, like "Plus de chiffres". | GitHub issue #38. The rhythm of the year is read first. The refresh replaces this part of the page without closing the table. |
| 165 | Opened in the middle of a month, the chart has 13 bars: its first and last months are partial. | The 12 months start tomorrow and touch 13 calendar months. Leaving one out, or adding two together, would not match the key figure or the detail. |
| 166 | This chart is HTML and CSS, not Chart.js. On a narrow page its bars lie down. | The amount of each month is written on it, for a screen reader too, at any width. The server hides the amounts in Private mode, and nothing is needed from the CDN. |
| 167 | An estimated amount is hatched, and "estimé" in the tooltip. It is about the amount, not the date (#157). | A colour already means an Envelope, and colour alone is not enough. |
| 168 | Both charts rank the Envelopes together: by Income received, then those that only expect a dividend, by amount expected. | An Envelope has one colour on the page, even before its first Income. |

## Interface language

| # | Decision | Why |
|---|---|---|
| 169 | The language is set once per request, in a context variable read by `t()` and the formats. No cookie or an unknown value means French, whatever the browser asks for. A full page renews the cookie with the value it holds, a fragment does not. | GitHub issue #50. Passing the language down every call would touch all the services. A refresh takes seconds: its answer would undo a language chosen meanwhile. |
| 170 | A request from a page asks for its fragments in the language of that page (header `Pecule-Language`), and a form says in a hidden field which language it was shown in. | The choice may change in another tab. `1,234` must not be read as 1.234 by one and 1234 by the other. |
| 171 | A refused form is shown again in the language it was shown in; the cookie keeps the newer choice. | The typed values are written back as typed: they only make sense in that language. |
| 172 | A failure of a price or a rate is kept as its text and values, and translated when shown. | It outlives the request that saw it. |
| 173 | A sentence is one entry of the catalogue, with placeholders. A count of zero can have its own sentence ("aucun achat"). The legal names of the Envelope types are not translated. | Words glued together do not translate, and French and English do not agree on the plural of zero. |
| 174 | The formats and the reading of typed numbers of the script are in `static/js/format.js`, tested with Node against the server. Without Node the test is skipped; the app never needs it. | The live calculations of the forms must agree with the server, and there is no build step. |
| 175 | A text without a translation fails the tests, and so does an accented French text written outside `t()`. A second test reads every page, empty and error states included, and looks for French words. | GitHub issue #51: a page is never half translated. The catalogue alone cannot see a text that bypasses it. |
| 176 | The setting is a form with two buttons, posted to `/settings/language`, which sets the cookie and shows Paramètres again. An unknown language is ignored. | It applies at once, without JavaScript too, and Safari forgets after 7 days a cookie set by a script. |
| 177 | A page with figures, or Paramètres, that "Back" shows in the former language is loaded again. A form is not. | A form keeps what was typed, and is read in its own language (#170). |
| 178 | "PRU" is "Average cost" in English, "Titre" is "Asset", "{n} revenus" is "{n} income entries". The names of the exported files stay in French. | GLOSSARY.md has no term for the first, avoids "security", and "income" has no plural. The issue wants the same export in both languages. |
| 179 | Names are sorted capitals and accents aside, by the server too ("alpha", "Beta", "Éclair"). | GitHub issue #51. French and English agree on that order; the order of the character codes put "Éclair" after "Zed". |

## Imports from CSV files

GitHub issue #39.

| # | Decision | Why |
|---|---|---|
| 180 | One format per kind of data, the one of its export. A template is the same file without the technical columns. `/import/envelopes` and `/import/transactions` work like the Income import (#129, #130). | Nothing else to learn, and an export is a backup that can be restored. |
| 181 | The separator is read from the header. With semicolons, decimal commas and dd/mm/yyyy dates are read too, for the three imports; with commas, they are refused. The encoding stays UTF-8 only. | A French Excel saves all three together. With commas, 05/06/2026 may come from an American Excel. Guessing an encoding would save wrong names silently. |
| 182 | Besides `manual_price` and `price_scale`, the transactions export gains `typed_prices`: every price typed for an Asset without quotes, by date, on its first row. | The issue names two columns, but also asks for the same key figures after a round trip: no provider can give a typed price back, and the gains of a Period depend on the older ones. |
| 183 | The example rows of a template have the Envelope "EXEMPLE - ligne a supprimer", and are refused as such. | Recognised by what must be changed anyway. Without accents, whatever a spreadsheet does to them. |
| 184 | Two transactions are copies with the same Envelope, ISIN, exchange, type, Origin, date, quantity, price and fees, not the FX rate. Rows of one file with different `transaction_id` are not copies of each other, but are still compared with what is stored. | The rate may be left empty in the file. Two identical orders of one day must survive a round trip without a click, and the same file twice still adds nothing. |
| 185 | A known Asset keeps its properties, whatever the file says, and only gains the typed prices of the days it lacks; another currency for the same listing is refused. A new one is described by its first row with a ticker. | Importing an old file must not undo a correction. The row that holds the typed prices may have been blocked the first time. |
| 186 | Sales are taken from the oldest, and only those in excess are refused. A Sale that would leave a stored one without shares is refused too. | The other rows can still be imported, and no stored Sale is ever left oversold. |
| 187 | A new Asset without a ticker on any row is one whose price is typed by hand. | Nothing can be fetched without a ticker, and older exports do not have `manual_price`. |
| 188 | An Envelope whose name is taken is never imported: left out when identical, refused otherwise. A duplicate cannot be accepted. | Names are unique (#52), and changing an Envelope by importing would be a surprise. |
| 189 | The "Compte par défaut" of a new database, alone, empty and unchanged, is replaced by the Envelopes of the file. The preview says so when it disappears. | A database always has one (#50): after a round trip, it would be an extra Envelope that nobody created. |
| 190 | After a round trip, a DRIP Lot is attached to its Reinvested dividend, no longer "created" by it. | Both are in the files, and the Lot comes first. Deleting the Income then keeps the Lot (#135). |

## Tax report

GitHub issue #40. The rules were read in December 2026, for the income of 2025.

| # | Decision | Why |
|---|---|---|
| 191 | Flat tax: 12.8 % of income tax. Social charges of 18.6 % on the gains of 2025, and of 17.2 % on its dividends and interest. | [Service-Public F2329](https://www.service-public.gouv.fr/particuliers/vosdroits/F2329). The law of 30 December 2025 raised the CSG on income from assets from 2025, and on income levied at source from 1 January 2026 only. The page of the law itself could not be opened, and no official page says it in as many words for the gains of 2025: the report states both rates under "À vérifier". |
| 192 | Taxable gain at the weighted average price, with purchase fees; a Sale does not change it. Sale fees are deducted, and each amount in a foreign currency is converted at the rate of its own day. | [BOI-RPPM-PVBMI-20-10-20-40](https://bofip.impots.gouv.fr/doctrine/BOI-RPPM-PVBMI-20-10-20-40), whose example (103 then 105, gains of 1 050 and 600) is a test. Fees: BOI-RPPM-PVBMI-20-10-20-10 § 40 and -20-10-10-10 § 260. FX: -20-10-10-10 § 20 and -20-10-20-20 § 170. |
| 193 | One average per ISIN and per Envelope: two listings share it, two Envelopes do not. Purchases before Sales on the same day. | Same page, § 40: the administration accepts one average per intermediary, which is what a broker reports. Listings of one ISIN are the same security. |
| 194 | An ESPP Lot costs its Market price, an RSU or DRIP Lot its unit price. | The discount is taxed as a salary, so it would be taxed twice. BOI-RPPM-PVBMI-20-10-20-20 says so for options (§ 160) and free shares (§ 370), not for an ESPP: the report asks to check. |
| 195 | Losses lower gains only: first those of the year, then the typed ones. They never lower dividends. | [BOI-RPPM-PVBMI-20-10-40](https://bofip.impots.gouv.fr/bofip/2841-PGP.html/identifiant=BOI-RPPM-PVBMI-20-10-40-20250410): ten years. One total is typed, not one per year: the oldest are for the owner to drop. |
| 196 | Dividends and interest are declared gross. The credit is the foreign tax withheld, up to the treaty rate and to the French tax. No credit for a country without a known rate. | Notice 2047-NOT (income of 2025), which lists the rates per country. What is above them is claimed from the foreign State, not from France. The report says how much gave no credit. |
| 197 | The country of a dividend is the one that starts the ISIN; interest without an ISIN has that of its Envelope. | It is what the imported files hold. A depositary receipt (an American ISIN for a foreign company) is therefore wrong, and to correct by hand. |
| 198 | 2DC: shares of France or of a treaty country. 2TS: funds, ETFs, other countries. 2TR: interest. A Compensation goes in no box and is listed apart. | Same notice. The difference between 2DC and 2TS changes nothing at the flat rate. A Compensation follows what it compensates for, which the file does not say. |
| 199 | Boxes 2AB, 3VH, 8PL and 8TT are marked "numéro de case à vérifier". | The site of the tax authority was under maintenance: their use could not be read in an official document. The others were. |
| 200 | Every Envelope held outside France, of any type, is one form 3916 – 3916 bis, even without a transaction. | [BOI-CF-CPF-30-20](https://bofip.impots.gouv.fr/bofip/580-PGP.html/identifiant=BOI-CF-CPF-30-20-20210526), [Service-Public A18891](https://www.service-public.gouv.fr/particuliers/actualites/A18891) (box 8UU). An Envelope has no closing date in Pécule: the report says that a closed account counts too. |
| 201 | The country of an Envelope is optional, never guessed. Without it, the Envelope counts as held in France and the report is incomplete. It is the last column of the export; an older file without it still matches. | A broker's name does not tell where the account is held. |
| 202 | The two personal amounts are typed on their own page and stored per country and year. Empty is not zero. They are not in the CSV exports. | A missing amount must not block the report, nor be taken for none. The three exports rebuild the portfolio; the backup holds the rest. |
| 203 | Country and year are in the address, and remembered in two cookies for a year. By default, the last full year. | Like the Interface language (#169). |
| 204 | The printable page is a page of its own: light, unfolded, and it hides nothing in Private mode, like the CSV. | It is a download. No dependency makes the PDF: the browser does. |
| 205 | The Netherlands can be chosen, and says that its rules are not there yet. | GitHub issue #41 adds them. |
| 206 | A split has no treatment of its own: once the purchases are corrected as Pécule asks, the average follows. Shares received for nothing lower it. RSU and DRIP Lots join the same average as the others. | BOI-RPPM-PVBMI-20-10-20-40 § 120 does so for bonus shares. The pages read say nothing of a plain split, nor of whether employee shares are kept apart: to check if both were sold in one year. |
| 207 | A box is never negative. Cancellations above what was received lower neither another box nor the tax, and the report states them. | Income of an earlier year that is taken back is corrected on the return of that year; which year it was is not in the file. |
| 208 | An Income or a transaction without its FX rate counts as in EUR, and makes the report incomplete. | Same fallback as the rest of the app, but here it has to be seen. |
| 209 | A dividend whose security was never bought in its Envelope takes the type of the same ISIN in another one. When Pécule does not know it at all, it is counted as a share and marked "type inconnu, à vérifier". | An ISIN does not tell a share from a fund. The tax is the same, only the box changes. |
| 210 | The credit boxes hold the sum of their rows. When cancellations make the estimate deduct less, the report gives both amounts. | The rows must add up to the box, and nothing says which one to lower. |
