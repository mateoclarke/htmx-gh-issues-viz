"""Bucket aggregation, projections, milestones, and server-rendered SVG charts."""

from __future__ import annotations

import calendar
import html
import math
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Literal
from urllib.parse import quote

Bucket = Literal["day", "week", "month", "quarter", "year"]
VALID_BUCKETS: tuple[Bucket, ...] = ("day", "week", "month", "quarter", "year")
PROJECTABLE_BUCKETS: frozenset[Bucket] = frozenset({"month", "quarter", "year"})

DAY_LOOKBACK_DAYS = 90
RATE_LOOKBACK_DAYS = 90
MILESTONE_TARGETS: tuple[int, ...] = (
    30_000,
    35_000,
    40_000,
    50_000,
    75_000,
    100_000,
    150_000,
    250_000,
)


@dataclass
class BucketPoint:
    label: str
    key: str
    count: int
    start: date
    end: date
    href: str
    is_current: bool = False
    projected_total: int | None = None  # end-of-period projection (current only)


@dataclass
class PeriodProjection:
    label: str
    so_far: int
    projected_total: int
    days_elapsed: int
    days_total: int
    daily_rate: float


@dataclass
class ChartData:
    bucket: Bucket
    points: list[BucketPoint]
    total: int
    average: float
    note: str | None
    range_start: str | None
    range_end: str | None
    projection: PeriodProjection | None = None


@dataclass
class MilestoneForecast:
    target: int
    already_reached: bool
    issues_remaining: int
    eta: date | None
    days_away: int | None
    label: str


@dataclass
class MilestoneReport:
    current_count: int
    live_count: int
    missing_count: int
    daily_rate: float
    rate_window_days: int
    rate_window_count: int
    milestones: list[MilestoneForecast]


def parse_bucket(value: str | None) -> Bucket:
    if value in VALID_BUCKETS:
        return value  # type: ignore[return-value]
    return "month"


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _day_cutoff_iso() -> str:
    cutoff = datetime.now(timezone.utc) - timedelta(days=DAY_LOOKBACK_DAYS)
    return cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")


def github_created_search_url(repo: str, start: date, end: date) -> str:
    """Link to GitHub issues filtered by created date range."""
    if start == end:
        q = f"is:issue created:{start.isoformat()}"
    else:
        q = f"is:issue created:{start.isoformat()}..{end.isoformat()}"
    return f"https://github.com/{repo}/issues?q={quote(q)}"


def _month_bounds(year: int, month: int) -> tuple[date, date]:
    last = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last)


def _quarter_bounds(year: int, quarter: int) -> tuple[date, date]:
    start_month = (quarter - 1) * 3 + 1
    end_month = start_month + 2
    return date(year, start_month, 1), _month_bounds(year, end_month)[1]


def _year_bounds(year: int) -> tuple[date, date]:
    return date(year, 1, 1), date(year, 12, 31)


def _current_period_key(bucket: Bucket, today: date | None = None) -> str:
    today = today or _today()
    if bucket == "month":
        return today.strftime("%Y-%m")
    if bucket == "quarter":
        q = (today.month - 1) // 3 + 1
        return f"{today.year}-Q{q}"
    if bucket == "year":
        return f"{today.year}"
    raise ValueError(f"No current period key for {bucket}")


def _bounds_for_key(bucket: Bucket, key: str) -> tuple[date, date]:
    if bucket == "day":
        d = datetime.strptime(key, "%Y-%m-%d").date()
        return d, d
    if bucket == "week":
        # key is Monday YYYY-MM-DD
        start = datetime.strptime(key, "%Y-%m-%d").date()
        return start, start + timedelta(days=6)
    if bucket == "month":
        year, month = map(int, key.split("-"))
        return _month_bounds(year, month)
    if bucket == "quarter":
        year_s, q_s = key.split("-Q")
        return _quarter_bounds(int(year_s), int(q_s))
    if bucket == "year":
        return _year_bounds(int(key))
    raise ValueError(f"Unknown bucket {bucket}")


def _group_expr(bucket: Bucket) -> str:
    if bucket == "day":
        return "substr(created_at, 1, 10)"
    if bucket == "week":
        # Monday of the week (SQLite %w: 0=Sunday)
        return (
            "date(substr(created_at, 1, 10), "
            "'-' || ((CAST(strftime('%w', substr(created_at, 1, 10)) AS INTEGER) + 6) % 7) "
            "|| ' days')"
        )
    if bucket == "month":
        return "substr(created_at, 1, 7)"
    if bucket == "quarter":
        return (
            "printf('%s-Q%d', substr(created_at, 1, 4), "
            "((CAST(substr(created_at, 6, 2) AS INTEGER) - 1) / 3) + 1)"
        )
    return "substr(created_at, 1, 4)"


def _format_label(bucket: Bucket, key: str) -> str:
    if bucket == "day":
        try:
            d = datetime.strptime(key, "%Y-%m-%d")
            return f"{d.strftime('%b')} {d.day}"
        except ValueError:
            return key
    if bucket == "week":
        try:
            d = datetime.strptime(key, "%Y-%m-%d")
            iso = d.isocalendar()
            week = iso[1] if isinstance(iso, tuple) else iso.week
            year = iso[0] if isinstance(iso, tuple) else iso.year
            return f"W{week} {year}"
        except ValueError:
            return key
    if bucket == "month":
        try:
            d = datetime.strptime(key, "%Y-%m")
            return d.strftime("%b %Y")
        except ValueError:
            return key
    return key


def _project_period(
    so_far: int, start: date, end: date, today: date
) -> PeriodProjection | None:
    if today < start:
        return None
    days_total = (end - start).days + 1
    # Cap elapsed at end of period; include today as a full day of observation
    last_counted = min(today, end)
    days_elapsed = (last_counted - start).days + 1
    if days_elapsed <= 0:
        return None
    daily_rate = so_far / days_elapsed
    projected_total = int(round(daily_rate * days_total))
    # Never project below what we already have
    projected_total = max(projected_total, so_far)
    return PeriodProjection(
        label=_period_label(start, end),
        so_far=so_far,
        projected_total=projected_total,
        days_elapsed=days_elapsed,
        days_total=days_total,
        daily_rate=daily_rate,
    )


def _period_label(start: date, end: date) -> str:
    if start.year == end.year and start.month == end.month and start.day == 1:
        if end.day >= 28 and start.month == end.month:
            return start.strftime("%B %Y")
    if start.month == 1 and start.day == 1 and end.month == 12 and end.day == 31:
        return str(start.year)
    if start.month in (1, 4, 7, 10) and start.day == 1:
        q = (start.month - 1) // 3 + 1
        if end == _quarter_bounds(start.year, q)[1]:
            return f"Q{q} {start.year}"
    return f"{start.isoformat()} – {end.isoformat()}"


def aggregate(
    conn: sqlite3.Connection,
    bucket: Bucket,
    repo: str = "cityofaustin/atd-data-tech",
) -> ChartData:
    group_expr = _group_expr(bucket)
    params: list[str] = []
    where = ""
    note: str | None = None
    today = _today()

    if bucket == "day":
        cutoff = _day_cutoff_iso()
        where = "WHERE created_at >= ?"
        params.append(cutoff)
        note = (
            f"Day view limited to the last {DAY_LOOKBACK_DAYS} days for readability. "
            "Click a bar to open matching issues on GitHub."
        )
    else:
        note = "Click a bar to open matching issues on GitHub."

    sql = f"""
        SELECT {group_expr} AS bucket_key, COUNT(*) AS cnt
        FROM issues
        {where}
        GROUP BY bucket_key
        ORDER BY bucket_key
    """
    rows = conn.execute(sql, params).fetchall()

    current_key = (
        _current_period_key(bucket, today) if bucket in PROJECTABLE_BUCKETS else None
    )
    projection: PeriodProjection | None = None
    points: list[BucketPoint] = []

    for row in rows:
        key = row["bucket_key"]
        if not key:
            continue
        count = int(row["cnt"])
        start, end = _bounds_for_key(bucket, key)
        is_current = current_key is not None and key == current_key and today <= end
        projected_total = None
        if is_current and bucket in PROJECTABLE_BUCKETS:
            projection = _project_period(count, start, end, today)
            if projection:
                projected_total = projection.projected_total

        points.append(
            BucketPoint(
                label=_format_label(bucket, key),
                key=key,
                count=count,
                start=start,
                end=end,
                href=github_created_search_url(repo, start, end),
                is_current=is_current,
                projected_total=projected_total,
            )
        )

    # If current period has zero issues yet, still compute a projection from empty?
    # Skip — nothing useful to show.

    total = sum(p.count for p in points)
    average = (total / len(points)) if points else 0.0
    return ChartData(
        bucket=bucket,
        points=points,
        total=total,
        average=average,
        note=note,
        range_start=points[0].key if points else None,
        range_end=points[-1].key if points else None,
        projection=projection,
    )


def recent_daily_rate(
    conn: sqlite3.Connection, lookback_days: int = RATE_LOOKBACK_DAYS
) -> tuple[float, int]:
    """Return (issues per day, issue count in window) over the lookback window."""
    today = _today()
    start = today - timedelta(days=lookback_days - 1)
    start_iso = start.strftime("%Y-%m-%dT00:00:00Z")
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM issues WHERE created_at >= ?",
        (start_iso,),
    ).fetchone()
    count = int(row["n"])
    return count / lookback_days, count


def milestone_report(conn: sqlite3.Connection) -> MilestoneReport:
    """Forecast milestones using cumulative issues (live + deleted/missing gaps)."""
    from app.db import sync_info

    today = _today()
    info = sync_info(conn)
    live = int(info["live_count"])
    missing = int(info["missing_count"])
    # Include deleted/missing numbers so forecasts match "issues ever opened"
    # (approx: max_number − live PRs).
    current = int(info["cumulative_count"])
    daily_rate, window_count = recent_daily_rate(conn)
    milestones: list[MilestoneForecast] = []

    for target in MILESTONE_TARGETS:
        if current >= target:
            milestones.append(
                MilestoneForecast(
                    target=target,
                    already_reached=True,
                    issues_remaining=0,
                    eta=None,
                    days_away=None,
                    label=f"{target:,}",
                )
            )
            continue
        remaining = target - current
        if daily_rate <= 0:
            milestones.append(
                MilestoneForecast(
                    target=target,
                    already_reached=False,
                    issues_remaining=remaining,
                    eta=None,
                    days_away=None,
                    label=f"{target:,}",
                )
            )
            continue
        days_away = int(math.ceil(remaining / daily_rate))
        eta = today + timedelta(days=days_away)
        milestones.append(
            MilestoneForecast(
                target=target,
                already_reached=False,
                issues_remaining=remaining,
                eta=eta,
                days_away=days_away,
                label=f"{target:,}",
            )
        )

    return MilestoneReport(
        current_count=current,
        live_count=live,
        missing_count=missing,
        daily_rate=daily_rate,
        rate_window_days=RATE_LOOKBACK_DAYS,
        rate_window_count=window_count,
        milestones=milestones,
    )


def render_svg(data: ChartData, width: int = 920, height: int = 360) -> str:
    """Render a bar chart as inline SVG HTML with clickable GitHub links."""
    if not data.points:
        return (
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 920 360" '
            'role="img" aria-label="No data">'
            '<text x="460" y="180" text-anchor="middle" fill="#5c6570" '
            'font-family="IBM Plex Sans, system-ui, sans-serif" font-size="16">'
            "No issue data yet. Run the sync script first."
            "</text></svg>"
        )

    margin_left, margin_right = 48, 16
    margin_top, margin_bottom = 24, 56
    plot_w = width - margin_left - margin_right
    plot_h = height - margin_top - margin_bottom

    display_values = [
        (p.projected_total if p.projected_total is not None else p.count)
        for p in data.points
    ]
    max_count = max(display_values) or 1
    n = len(data.points)
    gap = 1 if n > 120 else (2 if n > 40 else 4)
    bar_w = max(1.0, (plot_w - gap * (n - 1)) / n)

    grid_lines = []
    for i in range(5):
        y = margin_top + plot_h * (i / 4)
        value = int(round(max_count * (1 - i / 4)))
        grid_lines.append(
            f'<line x1="{margin_left}" y1="{y:.1f}" x2="{width - margin_right}" '
            f'y2="{y:.1f}" stroke="#e2e6ea" stroke-width="1"/>'
            f'<text x="{margin_left - 8}" y="{y + 4:.1f}" text-anchor="end" '
            f'fill="#6b7480" font-size="11" '
            f'font-family="IBM Plex Sans, system-ui, sans-serif">{value}</text>'
        )

    bars = []
    for i, point in enumerate(data.points):
        x = margin_left + i * (bar_w + gap)
        actual_h = (point.count / max_count) * plot_h
        actual_y = margin_top + plot_h - actual_h
        fill = "#2a8f7c" if point.is_current else "#1a6b5c"

        title_bits = [f"{point.label}: {point.count} issues"]
        if point.projected_total is not None and point.projected_total > point.count:
            title_bits.append(f"projected {point.projected_total} by period end")
        title_bits.append("click to view on GitHub")
        title = html.escape(" · ".join(title_bits))
        href = html.escape(point.href, quote=True)

        parts = [
            f'<a href="{href}" target="_blank" rel="noopener noreferrer">',
            f'<rect x="{x:.2f}" y="{actual_y:.2f}" width="{bar_w:.2f}" '
            f'height="{max(actual_h, 1):.2f}" fill="{fill}" rx="1" class="bar-actual">',
            f"<title>{title}</title></rect>",
        ]

        if (
            point.projected_total is not None
            and point.projected_total > point.count
        ):
            proj_h = (point.projected_total / max_count) * plot_h
            proj_y = margin_top + plot_h - proj_h
            extra_h = proj_h - actual_h
            parts.append(
                f'<rect x="{x:.2f}" y="{proj_y:.2f}" width="{bar_w:.2f}" '
                f'height="{max(extra_h, 1):.2f}" fill="#1a6b5c" fill-opacity="0.28" '
                f'stroke="#1a6b5c" stroke-width="1" stroke-dasharray="3 2" '
                f'rx="1" class="bar-projected">'
                f"<title>{title}</title></rect>"
            )

        parts.append("</a>")
        bars.append("".join(parts))

    label_count = min(8, n)
    step = max(1, (n - 1) // (label_count - 1)) if label_count > 1 else 1
    x_labels = []
    labeled_indexes = set(range(0, n, step))
    if n > 1:
        labeled_indexes.add(n - 1)
    for i in sorted(labeled_indexes):
        point = data.points[i]
        x = margin_left + i * (bar_w + gap) + bar_w / 2
        label = html.escape(point.label)
        x_labels.append(
            f'<text x="{x:.1f}" y="{height - 18}" text-anchor="middle" '
            f'fill="#5c6570" font-size="10" '
            f'font-family="IBM Plex Sans, system-ui, sans-serif">{label}</text>'
        )

    aria = html.escape(
        f"Issues created by {data.bucket}: {data.total} total across {n} buckets. "
        "Bars link to GitHub issue search for that period."
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
        f'viewBox="0 0 {width} {height}" '
        f'width="100%" height="auto" role="img" aria-label="{aria}" '
        f'class="throughput-chart">'
        f'<rect x="0" y="0" width="{width}" height="{height}" fill="#f7f5f1"/>'
        f"{''.join(grid_lines)}"
        f"{''.join(bars)}"
        f"{''.join(x_labels)}"
        f"</svg>"
    )
