# frozen_string_literal: true

require "sinatra"
require_relative "lib/db"
require_relative "lib/charts"

set :root, File.dirname(__FILE__)
set :views, File.join(settings.root, "views")
set :static, false

helpers do
  def number_with_delimiter(n)
    n.to_s.reverse.gsub(/(\d{3})(?=\d)/, '\\1,').reverse
  end

  def format_float(n, digits = 1)
    format("%.#{digits}f", n)
  end
end

def chart_context(bucket_param)
  bucket = Charts.parse_bucket(bucket_param)
  Db.with_connection do |db|
    info = Db.sync_info(db)
    repo = info[:repo] || "cityofaustin/atd-data-tech"
    if info[:has_data]
      data = Charts.aggregate(db, bucket, repo: repo)
      milestones = Charts.milestone_report(db)
    else
      data = Charts::ChartData.new(
        bucket: bucket,
        points: [],
        total: 0,
        average: 0.0,
        note: "Run scripts/sync_github.py to load issues.",
        range_start: nil,
        range_end: nil,
        projection: nil
      )
      milestones = nil
    end
    {
      bucket: bucket,
      buckets: Charts::VALID_BUCKETS,
      data: data,
      svg: Charts.render_svg(data),
      sync: info,
      milestones: milestones
    }
  end
end

get "/" do
  erb :index, layout: false, locals: chart_context(params["bucket"])
end

get "/chart" do
  erb :"partials/chart", layout: false, locals: chart_context(params["bucket"])
end
