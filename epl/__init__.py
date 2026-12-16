"""Premier League forecast: match odds, the table simulated to the end of the season, and team ratings.

A sibling of the MLS model in `mls/`, sharing its scoreline maths. Everything for the
Premier League lives under its own folders:

  data/epl/raw/      match history (football-data.co.uk), one file per season and division
  data/epl/ext/      ESPN snapshots: schedule, results, standings, lineups, match stats
  config/epl/        league rules, fitted parameters, market settings
  output/epl/        back-test results
  docs/premier-league/  the site's Premier League page and its data
"""
