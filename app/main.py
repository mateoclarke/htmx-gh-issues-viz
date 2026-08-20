"""FastAPI hypermedia app: GitHub issue throughput charts via htmx."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.charts import (
    VALID_BUCKETS,
    ChartData,
    aggregate,
    milestone_report,
    parse_bucket,
    render_svg,
)
from app.db import connect, ensure_db, sync_info

BASE_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BASE_DIR.parent

app = FastAPI(title="Issue Throughput")
app.mount("/static", StaticFiles(directory=PROJECT_ROOT / "static"), name="static")
templates = Jinja2Templates(directory=str(BASE_DIR / "templates"))


@app.on_event("startup")
def startup() -> None:
    ensure_db()


def _chart_context(bucket: str) -> dict:
    b = parse_bucket(bucket)
    with connect() as conn:
        info = sync_info(conn)
        repo = info["repo"] or "cityofaustin/atd-data-tech"
        if info["has_data"]:
            data = aggregate(conn, b, repo=repo)
            milestones = milestone_report(conn)
        else:
            data = ChartData(
                bucket=b,
                points=[],
                total=0,
                average=0.0,
                note="Run scripts/sync_github.py to load issues.",
                range_start=None,
                range_end=None,
                projection=None,
            )
            milestones = None
    return {
        "bucket": b,
        "buckets": VALID_BUCKETS,
        "data": data,
        "svg": render_svg(data),
        "sync": info,
        "milestones": milestones,
    }


@app.get("/", response_class=HTMLResponse)
async def index(
    request: Request,
    bucket: str = Query(default="month"),
) -> HTMLResponse:
    ctx = _chart_context(bucket)
    return templates.TemplateResponse(
        request,
        "index.html",
        {**ctx, "partial": False},
    )


@app.get("/chart", response_class=HTMLResponse)
async def chart(
    request: Request,
    bucket: str = Query(default="month"),
) -> HTMLResponse:
    ctx = _chart_context(bucket)
    return templates.TemplateResponse(
        request,
        "partials/chart.html",
        {**ctx, "partial": True},
    )
