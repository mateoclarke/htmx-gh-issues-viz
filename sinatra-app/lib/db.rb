# frozen_string_literal: true

require "sqlite3"
require "fileutils"
require "time"

module Db
  PROJECT_ROOT = File.expand_path("../..", __dir__)
  DB_PATH = File.join(PROJECT_ROOT, "data", "issues.db")

  SCHEMA = <<~SQL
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
  SQL

  module_function

  def ensure_db(path = DB_PATH)
    FileUtils.mkdir_p(File.dirname(path))
    with_connection(path) { |db| db.execute_batch(SCHEMA) }
    path
  end

  def with_connection(path = DB_PATH)
    ensure_db(path) unless File.exist?(path)
    db = SQLite3::Database.new(path)
    db.results_as_hash = true
    begin
      yield db
    ensure
      db.close
    end
  end

  def set_meta(db, key, value)
    db.execute(
      "INSERT INTO sync_meta(key, value) VALUES(?, ?) " \
      "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
      [key, value]
    )
  end

  def get_meta(db, key, default = nil)
    row = db.get_first_row("SELECT value FROM sync_meta WHERE key = ?", [key])
    row ? row["value"] : default
  end

  def get_meta_int(db, key, default = 0)
    raw = get_meta(db, key)
    return default if raw.nil?

    Integer(raw)
  rescue ArgumentError
    default
  end

  def issue_count(db)
    db.get_first_value("SELECT COUNT(*) FROM issues").to_i
  end

  def max_issue_number(db)
    db.get_first_value("SELECT MAX(number) FROM issues").to_i
  end

  def record_number_gaps(db, pr_numbers)
    pr_list = pr_numbers.map(&:to_i).uniq.sort
    live = issue_count(db)
    max_issue = max_issue_number(db)
    max_pr = pr_list.max || 0
    pr_count = pr_list.length
    max_number = [max_issue, max_pr].max
    missing = [0, max_number - live - pr_count].max
    cumulative = live + missing

    set_meta(db, "pr_count", pr_count.to_s)
    set_meta(db, "max_pr_number", max_pr.to_s)
    set_meta(db, "max_issue_number", max_issue.to_s)
    set_meta(db, "max_number", max_number.to_s)
    set_meta(db, "missing_count", missing.to_s)
    set_meta(db, "cumulative_count", cumulative.to_s)
    set_meta(db, "pr_numbers", pr_list.join(","))

    {
      live_count: live,
      pr_count: pr_count,
      max_issue_number: max_issue,
      max_pr_number: max_pr,
      max_number: max_number,
      missing_count: missing,
      cumulative_count: cumulative
    }
  end

  def refresh_number_gaps(db)
    raw = get_meta(db, "pr_numbers", "") || ""
    pr_numbers = raw.split(",").map(&:strip).select { |x| x.match?(/\A\d+\z/) }.map(&:to_i)
    if pr_numbers.empty? && get_meta_int(db, "pr_count").zero?
      live = issue_count(db)
      max_issue = max_issue_number(db)
      set_meta(db, "max_issue_number", max_issue.to_s)
      set_meta(db, "max_number", max_issue.to_s)
      set_meta(db, "missing_count", "0")
      set_meta(db, "cumulative_count", live.to_s)
      return {
        live_count: live,
        pr_count: 0,
        max_issue_number: max_issue,
        max_pr_number: 0,
        max_number: max_issue,
        missing_count: 0,
        cumulative_count: live
      }
    end
    record_number_gaps(db, pr_numbers)
  end

  def sync_info(db)
    live = issue_count(db)
    refresh_number_gaps(db) if live.positive?

    {
      count: live,
      live_count: live,
      missing_count: get_meta_int(db, "missing_count"),
      cumulative_count: get_meta_int(db, "cumulative_count", live),
      max_number: get_meta_int(db, "max_number", max_issue_number(db)),
      pr_count: get_meta_int(db, "pr_count"),
      last_synced_at: get_meta(db, "last_synced_at"),
      repo: get_meta(db, "repo", "cityofaustin/atd-data-tech"),
      has_data: live.positive?
    }
  end
end
