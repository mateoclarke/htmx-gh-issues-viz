# Issue Throughput

A small **Hypermedia-Driven Application (HDA)** that charts how many GitHub issues the [cityofaustin/atd-data-tech](https://github.com/cityofaustin/atd-data-tech/issues) team opens over time.

Built to experiment with [htmx](https://htmx.org) and the architecture described in [Hypermedia Systems](https://hypermedia.systems/hypermedia-a-reintroduction/): the server returns **HTML/SVG fragments**, not JSON chart payloads. Period toggles are hypermedia controls (`hx-get`) that swap the chart in place.

## How client and server interact

An HDA keeps application state and rendering on the **server**. The browser does not hold a chart model or call a JSON API. Instead, HTML itself describes the next request, and the response is more HTML.

### First load

1. Browser requests `GET /` (optionally `?bucket=month`).
2. FastAPI reads SQLite, aggregates counts, renders the full page with Jinja2 (nav, chart SVG, milestones).
3. Browser paints the document. htmx is loaded as a small script; it only activates elements that declare `hx-*` attributes.

No separate “fetch chart data” step — the chart arrives already drawn as SVG inside the HTML.

### Changing the time bucket (Day / Week / Month / …)

The period buttons look like this:

```html
<button
  hx-get="/chart?bucket=week"
  hx-target="#chart"
  hx-swap="innerHTML"
  hx-push-url="?bucket=week"
>
  Week
</button>
```

What that means in practice:

| Step | What happens |
| --- | --- |
| **Client sends** | An ordinary `GET /chart?bucket=week` via AJAX (htmx). Headers include `HX-Request: true`. There is **no JSON body** and no chart series payload from the client — only the query string. |
| **Server does** | Re-aggregates from SQLite for that bucket, builds a new SVG + caption in `partials/chart.html`. |
| **Server returns** | An **HTML fragment** (a `<section class="chart-panel">…</section>` containing stats text and inline SVG). Content-Type is HTML, not `application/json`. |
| **Client updates** | htmx finds `#chart` and replaces its **innerHTML** with the fragment (`hx-swap="innerHTML"`). The rest of the page (header, bucket nav, milestone table) stays put. `hx-push-url` updates the address bar to `?bucket=week` so the view is shareable/refreshable. |

```
Browser                         Server
   |                               |
   |  GET /chart?bucket=week       |
   |  (HX-Request: true)           |
   |------------------------------>|
   |                               |  SQL GROUP BY + render SVG
   |  200 text/html                |
   |  <section>…<svg>…</svg></section>
   |<------------------------------|
   |                               |
   |  swap into #chart             |
```

### What does *not* happen

- The client does **not** receive `{ "labels": [...], "values": [...] }` and draw with Chart.js/D3.
- The client does **not** keep a JavaScript domain model of issues.
- A full page reload is **not** required for bucket changes (though `GET /?bucket=week` still works for a cold load).

Bar clicks are plain SVG `<a href="https://github.com/…">` links (full navigation to GitHub), not htmx requests.

## Stack

| Piece | Choice |
| --- | --- |
| Hypermedia | HTML + server-rendered SVG |
| Client | Browser + htmx 2.x |
| Server | FastAPI + Jinja2 |
| Data | Local SQLite cache (`data/issues.db`) |
| Sync | GitHub GraphQL (`scripts/sync_github.py`) |

## Setup

```bash
cd htmx-issue-throughput
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Auth for sync: set `GITHUB_TOKEN`, or rely on an existing `gh auth login` session.

```bash
python scripts/sync_github.py
```

Full sync is ~300 GraphQL pages (~29k issues) and usually finishes in a few minutes.

## Run

```bash
source .venv/bin/activate
uvicorn app.main:app --reload --port 8765
```

Open [http://127.0.0.1:8765](http://127.0.0.1:8765). Use **Day / Week / Month / Quarter / Year** to retarget `/chart?bucket=…`. The URL updates via `hx-push-url` so views are shareable.

**Day view** is limited to the last 90 days so the bar chart stays readable; other buckets use the full history.

### Click a bar → GitHub

Each bar links to the repo’s issue list with a `created:` date-range query for that bucket (day, week, month, quarter, or year).

### Period projections

On **Month**, **Quarter**, and **Year** views, the current incomplete period shows:

- issues so far and the implied daily rate
- an end-of-period projection (`so_far / days_elapsed × days_in_period`)
- a hatched SVG segment for the projected remainder

Day and week views do not project.

### Milestone forecast

Below the chart, ETAs for 30k / 35k / 40k / 50k / 75k / 100k / … use the
**cumulative** issue total (live cached issues + deleted/missing numbers in the
shared issue/PR sequence), and assume the last 90 days’ average open rate continues.

## Why a local copy?

Live pagination over ~29k issues would burn rate limit and make every chart toggle wait on GitHub. Sync once into SQLite, then aggregation is a local `GROUP BY` — a fairer test of hypermedia UI latency.

## Is htmx suited for data viz?

**Yes, for this class of viz.** Discrete controls (change bucket → replace chart) map cleanly to large-grain HTML transfers. Aggregation and rendering stay on the server; the client only swaps markup.

**Less suited** for continuous interaction (brush, pan/zoom, drag-selection) where a round-trip per gesture would hurt. Those features belong in a client-side chart library or a hybrid island — the [book’s spreadsheet example](https://hypermedia.systems/hypermedia-a-reintroduction/) of when *not* to use hypermedia.

This prototype intentionally uses hand-rolled SVG (no Chart.js/D3) so the experiment stays a pure **HDA** (Hypermedia-Driven Application).
