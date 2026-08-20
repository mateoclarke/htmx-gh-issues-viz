# Issue Throughput

A small **Hypermedia-Driven Application (HDA)** that charts how many GitHub issues the [cityofaustin/atd-data-tech](https://github.com/cityofaustin/atd-data-tech/issues) team opens over time.

Built to experiment with [htmx](https://htmx.org) and the architecture described in [Hypermedia Systems](https://hypermedia.systems/hypermedia-a-reintroduction/): the server returns **HTML/SVG fragments**, not JSON chart payloads. Period toggles are hypermedia controls (`hx-get`) that swap the chart in place.

This repo ships **two backends** that share the same SQLite cache, static CSS, sync script, and htmx UI behavior:

| Backend | Folder | Templates |
| --- | --- | --- |
| **FastAPI** (Python) | [`fastapi-app/`](fastapi-app/) | Jinja2 |
| **Sinatra** (Ruby) | [`sinatra-app/`](sinatra-app/) | ERB |

## Layout

```
htmx-gh-issues-viz/
  data/                 # local issues.db (gitignored; shared by both apps)
  static/styles.css     # shared styles
  scripts/sync_github.py
  fastapi-app/          # Python + FastAPI + Jinja2
  sinatra-app/          # Ruby + Sinatra + ERB
  requirements.txt      # Python deps
```

## How client and server interact

An HDA keeps application state and rendering on the **server**. The browser does not hold a chart model or call a JSON API. Instead, HTML itself describes the next request, and the response is more HTML.

### First load

1. Browser requests `GET /` (optionally `?bucket=month`).
2. The backend reads SQLite, aggregates counts, renders the full page (nav, chart SVG, milestones).
3. Browser paints the document. htmx is loaded as a small script; it only activates elements that declare `hx-*` attributes.

No separate “fetch chart data” step — the chart arrives already drawn as SVG inside the HTML.

### Changing the time bucket (Day / Week / Month / …)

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

| Step | What happens |
| --- | --- |
| **Client sends** | `GET /chart?bucket=week` via AJAX (htmx). Headers include `HX-Request: true`. No JSON body — only the query string. |
| **Server does** | Re-aggregates from SQLite for that bucket, builds a new SVG + caption partial. |
| **Server returns** | An **HTML fragment** (`<section class="chart-panel">…</section>`). Content-Type is HTML. |
| **Client updates** | htmx replaces `#chart` innerHTML. Header/nav/milestones stay put. `hx-push-url` updates the address bar. |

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
   |  swap into #chart             |
```

Bar clicks are plain SVG `<a href="https://github.com/…">` links (full navigation to GitHub), not htmx requests.

## Shared data setup

Both backends read `data/issues.db`. Sync once with Python (works for either app):

```bash
cd htmx-gh-issues-viz
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# Auth: GITHUB_TOKEN / GH_TOKEN, or an existing `gh auth login` session
python scripts/sync_github.py
```

Full sync is ~300 GraphQL pages (~29k issues) and usually finishes in a few minutes.

---

## Run: FastAPI

```bash
cd htmx-gh-issues-viz
source .venv/bin/activate
uvicorn main:app --app-dir fastapi-app --reload --port 8765
```

Open [http://127.0.0.1:8765](http://127.0.0.1:8765).

`--app-dir fastapi-app` loads modules from that folder (hyphenated directory name is fine this way).

---

## Run: Sinatra

Needs **Ruby 3.1+** (Homebrew Ruby 4.x is fine) and Bundler. Check with `ruby -v`.

macOS **system Ruby 2.6** (`/usr/bin/ruby`) will **not** work — install a modern Ruby first.

**Homebrew (simplest):**

```bash
brew install ruby
# ensure $(brew --prefix ruby)/bin is early on PATH (see ~/.zshrc)
ruby -v   # e.g. 3.x or 4.x from Homebrew, not 2.6 from /usr/bin
```

Then:

```bash
cd htmx-gh-issues-viz/sinatra-app
bundle install
bundle exec rackup -p 8765
```

Open [http://127.0.0.1:8765](http://127.0.0.1:8765).

Same routes (`/`, `/chart?bucket=…`), same htmx attributes, same shared `static/` and `data/`.

> Only one process can bind port 8765 at a time. Stop the other backend (or pick another `-p`) before switching.

---

## Features (both backends)

**Day view** is limited to the last 90 days; other buckets use full history.

**Click a bar → GitHub** — each bar links to issues with a matching `created:` date range.

**Period projections** (month / quarter / year only) — current incomplete period shows so-far count, implied daily rate, end-of-period projection, and a hatched SVG remainder.

**Milestone forecast** — ETAs for 30k / 35k / … use the **cumulative** total (live issues + deleted/missing numbers in the shared issue/PR sequence) and the last 90 days’ open rate.

## Why a local copy?

Live pagination over ~29k issues would burn rate limit and make every chart toggle wait on GitHub. Sync once into SQLite, then aggregation is a local `GROUP BY`.

## Is htmx suited for data viz?

**Yes, for this class of viz.** Discrete controls (change bucket → replace chart) map cleanly to large-grain HTML transfers.

**Less suited** for continuous interaction (brush, pan/zoom) where a round-trip per gesture would hurt — see the [book’s spreadsheet example](https://hypermedia.systems/hypermedia-a-reintroduction/).

This prototype uses hand-rolled SVG (no Chart.js/D3) so the experiment stays a pure **HDA** (Hypermedia-Driven Application). Sinatra vs FastAPI here is only the server that emits HTML; the hypermedia client pattern is the same.
