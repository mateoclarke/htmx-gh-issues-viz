# frozen_string_literal: true

require "cgi"
require "date"
require "uri"
require_relative "db"

module Charts
  VALID_BUCKETS = %w[day week month quarter year].freeze
  PROJECTABLE_BUCKETS = %w[month quarter year].freeze
  DAY_LOOKBACK_DAYS = 90
  RATE_LOOKBACK_DAYS = 90
  MILESTONE_TARGETS = [30_000, 35_000, 40_000, 50_000, 75_000, 100_000, 150_000, 250_000].freeze

  BucketPoint = Struct.new(
    :label, :key, :count, :start, :end_date, :href, :is_current, :projected_total,
    keyword_init: true
  )
  PeriodProjection = Struct.new(
    :label, :so_far, :projected_total, :days_elapsed, :days_total, :daily_rate,
    keyword_init: true
  )
  ChartData = Struct.new(
    :bucket, :points, :total, :average, :note, :range_start, :range_end, :projection,
    keyword_init: true
  )
  MilestoneForecast = Struct.new(
    :target, :already_reached, :issues_remaining, :eta, :days_away, :label,
    keyword_init: true
  )
  MilestoneReport = Struct.new(
    :current_count, :live_count, :missing_count, :daily_rate,
    :rate_window_days, :rate_window_count, :milestones,
    keyword_init: true
  )

  module_function

  def parse_bucket(value)
    VALID_BUCKETS.include?(value) ? value : "month"
  end

  def today
    Time.now.utc.to_date
  end

  def day_cutoff_iso
    (Time.now.utc - (DAY_LOOKBACK_DAYS * 24 * 60 * 60)).strftime("%Y-%m-%dT%H:%M:%SZ")
  end

  def github_created_search_url(repo, start_date, end_date)
    q = if start_date == end_date
          "is:issue created:#{start_date.iso8601}"
        else
          "is:issue created:#{start_date.iso8601}..#{end_date.iso8601}"
        end
    "https://github.com/#{repo}/issues?q=#{URI.encode_www_form_component(q)}"
  end

  def month_bounds(year, month)
    start_d = Date.new(year, month, 1)
    [start_d, Date.new(year, month, -1)]
  end

  def quarter_bounds(year, quarter)
    start_month = ((quarter - 1) * 3) + 1
    month_bounds(year, start_month).then do |s, _|
      [s, month_bounds(year, start_month + 2)[1]]
    end
  end

  def year_bounds(year)
    [Date.new(year, 1, 1), Date.new(year, 12, 31)]
  end

  def current_period_key(bucket, day = today)
    case bucket
    when "month" then day.strftime("%Y-%m")
    when "quarter" then "#{day.year}-Q#{((day.month - 1) / 3) + 1}"
    when "year" then day.year.to_s
    else
      raise ArgumentError, "No current period key for #{bucket}"
    end
  end

  def bounds_for_key(bucket, key)
    case bucket
    when "day"
      d = Date.parse(key)
      [d, d]
    when "week"
      start_d = Date.parse(key)
      [start_d, start_d + 6]
    when "month"
      year, month = key.split("-").map(&:to_i)
      month_bounds(year, month)
    when "quarter"
      year_s, q_s = key.split("-Q")
      quarter_bounds(year_s.to_i, q_s.to_i)
    when "year"
      year_bounds(key.to_i)
    else
      raise ArgumentError, "Unknown bucket #{bucket}"
    end
  end

  def group_expr(bucket)
    case bucket
    when "day" then "substr(created_at, 1, 10)"
    when "week"
      "date(substr(created_at, 1, 10), '-' || ((CAST(strftime('%w', substr(created_at, 1, 10)) AS INTEGER) + 6) % 7) || ' days')"
    when "month" then "substr(created_at, 1, 7)"
    when "quarter"
      "printf('%s-Q%d', substr(created_at, 1, 4), ((CAST(substr(created_at, 6, 2) AS INTEGER) - 1) / 3) + 1)"
    else
      "substr(created_at, 1, 4)"
    end
  end

  def format_label(bucket, key)
    case bucket
    when "day"
      d = Date.parse(key)
      "#{d.strftime('%b')} #{d.day}"
    when "week"
      d = Date.parse(key)
      "W#{d.cweek} #{d.cwyear}"
    when "month"
      Date.strptime(key, "%Y-%m").strftime("%b %Y")
    else
      key
    end
  rescue ArgumentError
    key
  end

  def period_label(start_d, end_d)
    if start_d.year == end_d.year && start_d.month == end_d.month && start_d.day == 1 && end_d.day >= 28
      return start_d.strftime("%B %Y")
    end
    return start_d.year.to_s if start_d.month == 1 && start_d.day == 1 && end_d.month == 12 && end_d.day == 31

    if [1, 4, 7, 10].include?(start_d.month) && start_d.day == 1
      q = ((start_d.month - 1) / 3) + 1
      return "Q#{q} #{start_d.year}" if end_d == quarter_bounds(start_d.year, q)[1]
    end
    "#{start_d.iso8601} – #{end_d.iso8601}"
  end

  def project_period(so_far, start_d, end_d, day)
    return nil if day < start_d

    days_total = (end_d - start_d).to_i + 1
    last_counted = [day, end_d].min
    days_elapsed = (last_counted - start_d).to_i + 1
    return nil if days_elapsed <= 0

    daily_rate = so_far.to_f / days_elapsed
    projected_total = [so_far, (daily_rate * days_total).round].max
    PeriodProjection.new(
      label: period_label(start_d, end_d),
      so_far: so_far,
      projected_total: projected_total,
      days_elapsed: days_elapsed,
      days_total: days_total,
      daily_rate: daily_rate
    )
  end

  def aggregate(db, bucket, repo: "cityofaustin/atd-data-tech")
    expr = group_expr(bucket)
    params = []
    where = ""
    day = today

    if bucket == "day"
      where = "WHERE created_at >= ?"
      params << day_cutoff_iso
      note = "Day view limited to the last #{DAY_LOOKBACK_DAYS} days for readability. Click a bar to open matching issues on GitHub."
    else
      note = "Click a bar to open matching issues on GitHub."
    end

    sql = <<~SQL
      SELECT #{expr} AS bucket_key, COUNT(*) AS cnt
      FROM issues
      #{where}
      GROUP BY bucket_key
      ORDER BY bucket_key
    SQL
    rows = db.execute(sql, params)

    current_key = PROJECTABLE_BUCKETS.include?(bucket) ? current_period_key(bucket, day) : nil
    projection = nil
    points = []

    rows.each do |row|
      key = row["bucket_key"]
      next if key.nil? || key == ""

      count = row["cnt"].to_i
      start_d, end_d = bounds_for_key(bucket, key)
      is_current = !current_key.nil? && key == current_key && day <= end_d
      projected_total = nil
      if is_current && PROJECTABLE_BUCKETS.include?(bucket)
        projection = project_period(count, start_d, end_d, day)
        projected_total = projection&.projected_total
      end

      points << BucketPoint.new(
        label: format_label(bucket, key),
        key: key,
        count: count,
        start: start_d,
        end_date: end_d,
        href: github_created_search_url(repo, start_d, end_d),
        is_current: is_current,
        projected_total: projected_total
      )
    end

    total = points.sum(&:count)
    average = points.empty? ? 0.0 : total.to_f / points.length
    ChartData.new(
      bucket: bucket,
      points: points,
      total: total,
      average: average,
      note: note,
      range_start: points.first&.key,
      range_end: points.last&.key,
      projection: projection
    )
  end

  def recent_daily_rate(db, lookback_days = RATE_LOOKBACK_DAYS)
    start_d = today - (lookback_days - 1)
    start_iso = start_d.strftime("%Y-%m-%dT00:00:00Z")
    count = db.get_first_value("SELECT COUNT(*) FROM issues WHERE created_at >= ?", [start_iso]).to_i
    [count.to_f / lookback_days, count]
  end

  def milestone_report(db)
    info = Db.sync_info(db)
    live = info[:live_count]
    missing = info[:missing_count]
    current = info[:cumulative_count]
    daily_rate, window_count = recent_daily_rate(db)
    milestones = MILESTONE_TARGETS.map do |target|
      if current >= target
        MilestoneForecast.new(
          target: target, already_reached: true, issues_remaining: 0,
          eta: nil, days_away: nil, label: target.to_s.reverse.gsub(/(\d{3})(?=\d)/, '\\1,').reverse
        )
      elsif daily_rate <= 0
        MilestoneForecast.new(
          target: target, already_reached: false, issues_remaining: target - current,
          eta: nil, days_away: nil, label: target.to_s.reverse.gsub(/(\d{3})(?=\d)/, '\\1,').reverse
        )
      else
        remaining = target - current
        days_away = (remaining / daily_rate).ceil
        MilestoneForecast.new(
          target: target, already_reached: false, issues_remaining: remaining,
          eta: today + days_away, days_away: days_away,
          label: target.to_s.reverse.gsub(/(\d{3})(?=\d)/, '\\1,').reverse
        )
      end
    end

    MilestoneReport.new(
      current_count: current,
      live_count: live,
      missing_count: missing,
      daily_rate: daily_rate,
      rate_window_days: RATE_LOOKBACK_DAYS,
      rate_window_count: window_count,
      milestones: milestones
    )
  end

  def render_svg(data, width: 920, height: 360)
    if data.points.empty?
      return <<~SVG
        <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 920 360" role="img" aria-label="No data">
          <text x="460" y="180" text-anchor="middle" fill="#5c6570" font-family="IBM Plex Sans, system-ui, sans-serif" font-size="16">
            No issue data yet. Run the sync script first.
          </text>
        </svg>
      SVG
    end

    margin_left = 48
    margin_right = 16
    margin_top = 24
    margin_bottom = 56
    plot_w = width - margin_left - margin_right
    plot_h = height - margin_top - margin_bottom

    display_values = data.points.map { |p| p.projected_total || p.count }
    max_count = display_values.max
    max_count = 1 if max_count.nil? || max_count.zero?
    n = data.points.length
    gap = n > 120 ? 1 : (n > 40 ? 2 : 4)
    bar_w = [(plot_w - (gap * (n - 1))).to_f / n, 1.0].max

    grid_lines = (0...5).map do |i|
      y = margin_top + (plot_h * (i / 4.0))
      value = ((max_count * (1 - (i / 4.0))).round)
      <<~PART
        <line x1="#{margin_left}" y1="#{format('%.1f', y)}" x2="#{width - margin_right}" y2="#{format('%.1f', y)}" stroke="#e2e6ea" stroke-width="1"/>
        <text x="#{margin_left - 8}" y="#{format('%.1f', y + 4)}" text-anchor="end" fill="#6b7480" font-size="11" font-family="IBM Plex Sans, system-ui, sans-serif">#{value}</text>
      PART
    end

    bars = data.points.each_with_index.map do |point, i|
      x = margin_left + (i * (bar_w + gap))
      actual_h = (point.count.to_f / max_count) * plot_h
      actual_y = margin_top + plot_h - actual_h
      fill = point.is_current ? "#2a8f7c" : "#1a6b5c"
      title_bits = ["#{point.label}: #{point.count} issues"]
      if point.projected_total && point.projected_total > point.count
        title_bits << "projected #{point.projected_total} by period end"
      end
      title_bits << "click to view on GitHub"
      title = CGI.escapeHTML(title_bits.join(" · "))
      href = CGI.escapeHTML(point.href)

      parts = []
      parts << %(<a href="#{href}" target="_blank" rel="noopener noreferrer">)
      parts << %(<rect x="#{format('%.2f', x)}" y="#{format('%.2f', actual_y)}" width="#{format('%.2f', bar_w)}" height="#{format('%.2f', [actual_h, 1].max)}" fill="#{fill}" rx="1" class="bar-actual"><title>#{title}</title></rect>)
      if point.projected_total && point.projected_total > point.count
        proj_h = (point.projected_total.to_f / max_count) * plot_h
        proj_y = margin_top + plot_h - proj_h
        extra_h = proj_h - actual_h
        parts << %(<rect x="#{format('%.2f', x)}" y="#{format('%.2f', proj_y)}" width="#{format('%.2f', bar_w)}" height="#{format('%.2f', [extra_h, 1].max)}" fill="#1a6b5c" fill-opacity="0.28" stroke="#1a6b5c" stroke-width="1" stroke-dasharray="3 2" rx="1" class="bar-projected"><title>#{title}</title></rect>)
      end
      parts << "</a>"
      parts.join
    end

    label_count = [8, n].min
    step = label_count > 1 ? [(n - 1) / (label_count - 1), 1].max : 1
    labeled = (0...n).step(step).to_a
    labeled << (n - 1) if n > 1
    x_labels = labeled.uniq.sort.map do |i|
      point = data.points[i]
      x = margin_left + (i * (bar_w + gap)) + (bar_w / 2)
      %(<text x="#{format('%.1f', x)}" y="#{height - 18}" text-anchor="middle" fill="#5c6570" font-size="10" font-family="IBM Plex Sans, system-ui, sans-serif">#{CGI.escapeHTML(point.label)}</text>)
    end

    aria = CGI.escapeHTML(
      "Issues created by #{data.bucket}: #{data.total} total across #{n} buckets. Bars link to GitHub issue search for that period."
    )
    <<~SVG
      <svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" viewBox="0 0 #{width} #{height}" width="100%" height="auto" role="img" aria-label="#{aria}" class="throughput-chart">
        <rect x="0" y="0" width="#{width}" height="#{height}" fill="#f7f5f1"/>
        #{grid_lines.join}
        #{bars.join}
        #{x_labels.join}
      </svg>
    SVG
  end
end
