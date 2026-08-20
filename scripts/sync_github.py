#!/usr/bin/env python3
"""Sync cityofaustin/atd-data-tech issues into local SQLite via GitHub GraphQL."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx

# Allow importing fastapi-app modules when run as a script
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "fastapi-app"))

from db import (  # noqa: E402
    connect,
    ensure_db,
    mark_synced,
    record_number_gaps,
    upsert_issues,
)

DEFAULT_OWNER = "cityofaustin"
DEFAULT_REPO = "atd-data-tech"
GRAPHQL_URL = "https://api.github.com/graphql"

QUERY = """
query($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    issues(first: 100, after: $cursor, orderBy: {field: CREATED_AT, direction: ASC}) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        number
        title
        state
        createdAt
        author {
          login
        }
      }
    }
  }
}
"""

PRS_QUERY = """
query($owner: String!, $name: String!, $cursor: String) {
  repository(owner: $owner, name: $name) {
    pullRequests(first: 100, after: $cursor, orderBy: {field: CREATED_AT, direction: ASC}) {
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        number
      }
    }
  }
}
"""


def resolve_token(explicit: str | None) -> str:
    if explicit:
        return explicit
    env = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if env:
        return env
    try:
        result = subprocess.run(
            ["gh", "auth", "token"],
            check=True,
            capture_output=True,
            text=True,
        )
        token = result.stdout.strip()
        if token:
            return token
    except (subprocess.CalledProcessError, FileNotFoundError):
        pass
    raise SystemExit(
        "No GitHub token found. Set GITHUB_TOKEN or run `gh auth login`."
    )


def fetch_page(
    client: httpx.Client, owner: str, name: str, cursor: str | None
) -> dict:
    response = client.post(
        GRAPHQL_URL,
        json={
            "query": QUERY,
            "variables": {"owner": owner, "name": name, "cursor": cursor},
        },
    )
    response.raise_for_status()
    payload = response.json()
    if "errors" in payload:
        raise RuntimeError(payload["errors"])
    return payload["data"]["repository"]["issues"]


def fetch_all_pr_numbers(
    client: httpx.Client, owner: str, name: str
) -> list[int]:
    cursor: str | None = None
    numbers: list[int] = []
    while True:
        response = client.post(
            GRAPHQL_URL,
            json={
                "query": PRS_QUERY,
                "variables": {"owner": owner, "name": name, "cursor": cursor},
            },
        )
        response.raise_for_status()
        payload = response.json()
        if "errors" in payload:
            raise RuntimeError(payload["errors"])
        prs = payload["data"]["repository"]["pullRequests"]
        numbers.extend(node["number"] for node in prs["nodes"] if node)
        if not prs["pageInfo"]["hasNextPage"]:
            break
        cursor = prs["pageInfo"]["endCursor"]
        time.sleep(0.05)
    return numbers


def sync(owner: str, name: str, token: str) -> None:
    ensure_db()
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "User-Agent": "htmx-issue-throughput-sync",
    }
    cursor: str | None = None
    total = 0
    page = 0

    with httpx.Client(headers=headers, timeout=60.0) as client, connect() as conn:
        while True:
            page += 1
            issues_conn = fetch_page(client, owner, name, cursor)
            nodes = issues_conn["nodes"]
            batch = [
                {
                    "number": node["number"],
                    "title": node["title"] or "",
                    "state": (node["state"] or "").lower(),
                    "author": (node.get("author") or {}).get("login"),
                    "created_at": node["createdAt"],
                }
                for node in nodes
                if node
            ]
            upsert_issues(conn, batch)
            total += len(batch)
            print(f"page {page}: +{len(batch)} (total {total})", flush=True)

            page_info = issues_conn["pageInfo"]
            if not page_info["hasNextPage"]:
                break
            cursor = page_info["endCursor"]
            time.sleep(0.05)  # be polite to the API

        print("Fetching pull request numbers for gap accounting…", flush=True)
        pr_numbers = fetch_all_pr_numbers(client, owner, name)
        gaps = record_number_gaps(conn, pr_numbers)
        mark_synced(conn, f"{owner}/{name}")

    print(f"Done. Synced {total} issues into data/issues.db")
    print(
        f"Gap accounting: live={gaps['live_count']} "
        f"missing/deleted={gaps['missing_count']} "
        f"cumulative={gaps['cumulative_count']} "
        f"max=#{gaps['max_number']} prs={gaps['pr_count']}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", default=DEFAULT_OWNER)
    parser.add_argument("--repo", default=DEFAULT_REPO)
    parser.add_argument("--token", default=None, help="GitHub token (or GITHUB_TOKEN)")
    args = parser.parse_args()
    token = resolve_token(args.token)
    sync(args.owner, args.repo, token)


if __name__ == "__main__":
    main()
