"""SQLite helpers for the local GitHub issues cache."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = PROJECT_ROOT / "data" / "issues.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS issues (
    number INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    state TEXT NOT NULL,
    author TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_issues_created_at ON issues(created_at);

CREATE TABLE IF NOT EXISTS sync_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


def ensure_db(path: Path | None = None) -> Path:
    db_path = path or DB_PATH
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with connect(db_path) as conn:
        conn.executescript(SCHEMA)
    return db_path


@contextmanager
def connect(path: Path | None = None) -> Iterator[sqlite3.Connection]:
    db_path = path or DB_PATH
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO sync_meta(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


def get_meta(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute(
        "SELECT value FROM sync_meta WHERE key = ?", (key,)
    ).fetchone()
    return row["value"] if row else default


def get_meta_int(conn: sqlite3.Connection, key: str, default: int = 0) -> int:
    raw = get_meta(conn, key)
    if raw is None:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def issue_count(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COUNT(*) AS n FROM issues").fetchone()
    return int(row["n"])


def max_issue_number(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT MAX(number) AS n FROM issues").fetchone()
    return int(row["n"] or 0)


def record_number_gaps(
    conn: sqlite3.Connection, pr_numbers: Iterable[int]
) -> dict[str, int]:
    """
    Account for holes in GitHub's shared issue/PR number space.

    missing = max(max_issue, max_pr) - live_issues - live_prs
    cumulative_issues ≈ live_issues + missing  (= max_number - live_prs)
    (missing may include deleted PRs; we cannot separate those via the API.)
    """
    pr_list = sorted({int(n) for n in pr_numbers})
    live = issue_count(conn)
    max_issue = max_issue_number(conn)
    max_pr = max(pr_list) if pr_list else 0
    pr_count = len(pr_list)
    max_number = max(max_issue, max_pr)
    missing = max(0, max_number - live - pr_count)
    cumulative = live + missing

    set_meta(conn, "pr_count", str(pr_count))
    set_meta(conn, "max_pr_number", str(max_pr))
    set_meta(conn, "max_issue_number", str(max_issue))
    set_meta(conn, "max_number", str(max_number))
    set_meta(conn, "missing_count", str(missing))
    set_meta(conn, "cumulative_count", str(cumulative))
    set_meta(conn, "pr_numbers", ",".join(str(n) for n in pr_list))

    return {
        "live_count": live,
        "pr_count": pr_count,
        "max_issue_number": max_issue,
        "max_pr_number": max_pr,
        "max_number": max_number,
        "missing_count": missing,
        "cumulative_count": cumulative,
    }


def refresh_number_gaps(conn: sqlite3.Connection) -> dict[str, int]:
    """Recompute gaps using PR numbers stored in sync_meta (if any)."""
    raw = get_meta(conn, "pr_numbers", "") or ""
    pr_numbers = [int(x) for x in raw.split(",") if x.strip().isdigit()]
    if not pr_numbers and get_meta_int(conn, "pr_count") == 0:
        live = issue_count(conn)
        max_issue = max_issue_number(conn)
        set_meta(conn, "max_issue_number", str(max_issue))
        set_meta(conn, "max_number", str(max_issue))
        set_meta(conn, "missing_count", "0")
        set_meta(conn, "cumulative_count", str(live))
        return {
            "live_count": live,
            "pr_count": 0,
            "max_issue_number": max_issue,
            "max_pr_number": 0,
            "max_number": max_issue,
            "missing_count": 0,
            "cumulative_count": live,
        }
    return record_number_gaps(conn, pr_numbers)


def sync_info(conn: sqlite3.Connection) -> dict[str, Any]:
    live = issue_count(conn)
    if live > 0:
        refresh_number_gaps(conn)

    last_synced = get_meta(conn, "last_synced_at")
    repo = get_meta(conn, "repo", "cityofaustin/atd-data-tech")
    missing = get_meta_int(conn, "missing_count")
    cumulative = get_meta_int(conn, "cumulative_count", live)
    max_number = get_meta_int(conn, "max_number", max_issue_number(conn))
    pr_count = get_meta_int(conn, "pr_count")
    return {
        "count": live,
        "live_count": live,
        "missing_count": missing,
        "cumulative_count": cumulative,
        "max_number": max_number,
        "pr_count": pr_count,
        "last_synced_at": last_synced,
        "repo": repo,
        "has_data": live > 0,
    }


def upsert_issues(conn: sqlite3.Connection, issues: list[dict[str, Any]]) -> int:
    conn.executemany(
        """
        INSERT INTO issues(number, title, state, author, created_at)
        VALUES(:number, :title, :state, :author, :created_at)
        ON CONFLICT(number) DO UPDATE SET
            title = excluded.title,
            state = excluded.state,
            author = excluded.author,
            created_at = excluded.created_at
        """,
        issues,
    )
    return len(issues)


def mark_synced(conn: sqlite3.Connection, repo: str) -> None:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    set_meta(conn, "last_synced_at", now)
    set_meta(conn, "repo", repo)
