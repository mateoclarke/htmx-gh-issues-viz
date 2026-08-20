# frozen_string_literal: true

require "rack/static"

ROOT = File.expand_path("..", __dir__)

use Rack::Static,
    urls: ["/static"],
    root: ROOT

require_relative "app"

run Sinatra::Application
