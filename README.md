# Odds & Ends

Every match, end to end.


Match-by-match win/draw/loss probabilities for Major League Soccer and the Premier League,
projected standings with playoff, title and relegation odds, the playoff bracket, team power
ratings, and a live match view.

Site: https://ka82205.github.io/mls-forecast/

- The front page shows both leagues at a glance: the next matches, the latest results, the Premier
  League table and where MLS stands. The MLS and Premier League tabs at the top right open each
  league's full site.
- MLS: https://ka82205.github.io/mls-forecast/mls/ (older links to the front page with a page
  address after `#` are sent there)
- Premier League: https://ka82205.github.io/mls-forecast/premier-league/

The front page's script is `docs/assets/hub.js`. Both league pages run `docs/assets/site.js`,
which reads the league and where its data lives from the page's `<html>` tag.

## MLS

The MLS site follows the season by itself. Before and during the regular season it shows every
upcoming match, projected standings and playoff, Supporters' Shield and MLS Cup chances. Once the
regular season ends it switches to the bracket. Nothing in the code names a year: seasons, the
schedule and the standings come from the data, and the playoff format comes from
`config/league.json`.

## How the model works

**1. Match performance.** After every match each team gets a performance score in goal units:

- **Expected goals**, with shots taken while the score was level counted in full and shots taken
  while ahead or behind discounted (trailing teams pile on low-value shots; leading teams sit back).
- **A share of actual goals**, because finishing and goalkeeping are partly skill.
- **Buildup goals added (g+)**: the value a team created by passing, dribbling and receiving,
  above the league average. This is the pressure that never turned into shots.

**2. Team ratings.** Every team has an attack and a defence rating. Before a match the model
expects `exp(league level + home edge + attack - opponent defence)` goals for each side; after
it, both ratings move toward what the performance score says. Ratings carry over between seasons
only partly, expansion teams start below average, and the home edge drifts with results (MLS home
teams win less often than they did a decade ago).

**3. Win/draw/loss.** Expected goals feed a Dixon-Coles scoreline model, which corrects plain
Poisson's tendency to under-predict 0-0 and 1-1 draws. Every parameter is fit on past seasons by
minimising out-of-sample prediction error, and the model is checked for calibration.

**4. The rest of the season.** Every remaining league match is played out 20,000 times with
today's ratings. Each simulated table is ranked with the league's tiebreakers (points, wins, goal
difference, goals scored), seeds the playoffs, and the bracket is played too. That gives projected
points and the chances to make the playoffs, finish first, win the Supporters' Shield and win
MLS Cup.

**5. Playoffs: who advances.** A playoff game cannot end level, so the 90-minute draw chance is
resolved by each round's rule in `config/league.json`. In the current format:

| Round | After 90 minutes level |
|---|---|
| Wild Card | Penalties |
| Round One (best of 3; higher seed hosts games 1 and 3) | Penalties, every game |
| Conference semifinals, finals, MLS Cup | 30 minutes extra time, then penalties |

Shootouts are treated as 50/50.

**6. During a match.** The model makes no live forecast: each match forecast locks at kickoff.
From the 30th minute or the first goal, whichever comes first, the match page shows Polymarket's
prices instead (who advances in a knockout game; win, draw and loss in a league match), read in
the browser every 5 seconds. They are not an input to the model.

## Data

| Source | Used for | Where it lands |
|---|---|---|
| [American Soccer Analysis](https://www.americansocceranalysis.com/) API | Results, xG (all shots and level-score shots), passing, goals added, 2013 onward | `data/raw/` |
| ESPN public feed | The season's schedule and results, standings, club names, colours and crest addresses, lineups, live match state | `data/ext/`, and read directly by the site during matches |
| League player status report | Injuries and suspensions, entered by hand | `config/availability.json` |
| Polymarket public API | Which match and MLS Cup markets exist, and the identifiers their prices are published under. The prices themselves are read by the site during matches and never stored | `data/ext/polymarket.json` |

**Crests.** The pages are dark, so they use the version of each crest that ESPN makes for dark
backgrounds (Tottenham's navy cockerel comes in white). Some crests are still mostly dark there, such
as a black roundel with a thin coloured rim. `mls/crests.py` measures every crest on the site's panel
colour, once per crest address (`data/ext/crests.json`, `data/epl/ext/crests.json`): its average
brightness and the share of it with a contrast of at least 3:1. A club whose crest falls short of
either bar is drawn with its usual crest on a small cream disc instead.

## Pipeline

```
pip install -r requirements.txt
python run.py fetch current       # new and corrected matches; the whole history on a first run
python run.py check               # fails if matches that finished days ago are missing
python run.py names               # club and head-coach names only (fetch does this too)
python run.py fit                 # fit parameters, holding out the four most recent seasons
python run.py backtest            # held-out scores, calibration, ablation
python run.py refit-if-due        # validate and refit once a new season has been completed
python run.py ext                 # schedule, results, standings, lineups
python run.py site                # docs/data/forecast.json for the website
```

Seasons are named the way American Soccer Analysis names them: `2026` for a calendar-year season,
something like `2027-28` for one that spans two years. `fetch current` tries the likely names for
today's date and keeps the ones that exist, so the move to a summer-to-spring calendar needs no
code change. Season names sort correctly as text, which is all the model needs.

`fetch` downloads only what it needs. The games list says when American Soccer Analysis last
updated each match, so a finished match is downloaded when it is not saved yet or has been
updated since; every other saved row stays as it is. Add `--full` to download every match again.

`python run.py site` builds everything the site shows: team ratings, standings, the simulation of
the rest of the season (or of the bracket, once the playoffs start), a forecast for every match
in the next week or so (always at least the next full round), lineups, match notes and form. It
is deterministic, so the file only changes when the inputs do. A season ESPN has started but the
match history has not reached yet gets the between-seasons rating carryover straight away, so
opening-day forecasts are not stale.

**History.** Every forecast the site published is frozen at kickoff and, once the match is final,
graded and added to `data/history.json`, which is never edited or pruned. The site's History page
shows that record next to a replay of the held-out seasons (each match predicted from earlier
matches only, with parameters fit only on the training seasons), scored with Brier, log loss,
top-pick accuracy and calibration against a base-rates benchmark. The replay is labelled as such:
the site did not publish it at the time.

**Locked forecasts.** While a match is still to be played, its forecast is rewritten on every
build and stored in `data/locked.json`. Once the match kicks off the stored forecast is never
touched again; the site shows it as the pre-match forecast during and after the match.

### Automation

- `.github/workflows/live.yml` runs every 20 minutes and on changes to code or config: ESPN
  snapshot, site build, commit if anything changed.
- `.github/workflows/update.yml` runs four times a day: adds new and corrected matches to the
  match history, refits the parameters if a season has been completed since the last fit, then
  the same snapshot and build. Run it by hand with **refit** ticked to force a refit, or **full**
  to download every match of the season again.
- If American Soccer Analysis does not answer, the update goes on with the saved matches, notes
  it in the run's log and tries again next time. Its last step (`python run.py check`) fails the
  run once a match that finished more than four days ago is still missing, whatever the reason.
  The Premier League update goes on without football-data.co.uk in the same way: ESPN's match
  stats cover recent matches there.
- While a match is on or due within 12 hours, each live run starts the next one itself
  (`.github/scripts/next-run.sh`): every 10 minutes from 90 minutes before kickoff until the
  result is in, up to 30 minutes apart before that. The four-times-a-day update starts them
  too. GitHub runs scheduled jobs late when it is busy, so this keeps results coming in.
- Both start from the newest commit on `main` and publish through
  `.github/scripts/publish.sh`, which commits whole folders (`data/`, `docs/data/`, and for
  the update `config/` and `output/`) so nothing the build writes is left behind. If another
  push lands first, the run rebuilds on top of it instead of merging generated files.

## Things to maintain by hand

- **`config/availability.json`**: before each round, copy the entries from the league's player
  status report, set `updated`, and list the match days it covers (US Eastern dates) in `covers`.
  Saving the file rebuilds the site.
- **`config/league.json`**: points, tiebreakers and playoff formats. A format lists its rounds in
  order; each round names its ties by seed (`1`) or by the winner of an earlier tie (`"R1.2"`),
  says whether it is one game or a best of three, and whether a level game goes to extra time or
  straight to penalties. `formats_by_date` says which format applies to seasons starting in a date
  range. The 2027 Sprint Season format is entered from the league's announcement (top eight per
  conference, single elimination, better record hosts); the pairings and extra-time rule are
  assumed until MLS confirms them, and the site says so. When MLS announces the 2027-28 playoff
  format, add it here and point a date range at it.
- **`config/market.json`**: Polymarket, the prediction market the match pages link to. A match's
  market is named from the match date (US Eastern) and the two clubs' codes; `codes` maps each
  club's site abbreviation to Polymarket's. A new club needs a code here.

## Checking the model

`python tests/test_pipeline.py` runs the model on synthetic data with known team strengths and
checks that probabilities are valid, the home edge is recovered, draws are calibrated, and the
playoff maths matches the closed-form formulas.

The backtest's ablation table shows whether each input earns its place: the model is re-scored
without the pressure index, with goals only, and so on. The site's Model notes page shows the
held-out calibration.

## Premier League

The site's second league, at https://ka82205.github.io/mls-forecast/premier-league/. It shares the
site's look and page script (`docs/assets/site.js`), and has its own code (`epl/`), data
(`data/epl/`), settings (`config/epl/`), back-test results (`output/epl/`) and workflows
(`epl-update.yml`, `epl-live.yml`).

**Data.** No free source has published expected goals for the Premier League since FBref lost its
Opta data in January 2026 (and Understat is down), so the model makes its own:

| Source | Used for | Where it lands |
|---|---|---|
| [football-data.co.uk](https://www.football-data.co.uk/) | Every Premier League match from 2000-01 (results, shots, shots on target, corners, cards, bookmakers' odds) and every Championship season from 1999-00 (for promoted clubs) | `data/epl/raw/E0/`, `data/epl/raw/E1/` |
| ESPN match commentary | Every attempt since 2010-11, reduced to codes: result, foot or header, where it was taken from, how it was set up, the minute and the score before it; plus each match's box score | `data/epl/raw/espn/` |
| ESPN public feed | Schedule, results, the table (with any points deduction), lineups, live match state | `data/epl/ext/`, and read by the site during matches |
| Polymarket public API | Which match markets exist and their price identifiers; club codes are matched by name | `data/epl/ext/polymarket.json` |

**Model.** The MLS model's structure with Premier League inputs:

1. *Our expected goals* (`epl/xg.py`): a logistic regression on the commentary codes, from
   2013-14 on, when ESPN's commentary covers every match in one style. Direct free kicks and fast
   breaks are left out because the commentary words those goals differently from the misses.
2. *Performance*: expected goals (or, before 2013-14, shots on target and corners) turned into
   goals with a running ratio, blended with real goals. A match with a red card counts for less.
3. *Ratings*: attack and defence, updated after every match; faster early in a season; promoted
   clubs start from where promoted clubs usually start, moved by their Championship goal
   difference. The home edge follows about the last two seasons of results (set, not fit: the fit
   could not tell a slow drift from that one, and home advantage has shrunk since 2020).
4. *Match odds*: Dixon-Coles, as for MLS.
5. *The season*: the rest of the season played out 20,000 times from the league's own table, each
   run first giving every club a random shift in strength. The size of that shift
   (`config/epl/season.json`) is set by `python -m epl calibrate`: replaying past seasons from
   three points each, it is the spread that made those projections as uncertain as they turned out.

**Testing.** Fit on 2000-01 to 2022-23 (the expected-goals model too), scored on 2023-24 onward,
and compared with the bookmakers' closing odds on the same matches (never an input):
`output/epl/benchmark_validation.json`, `output/epl/ablation_validation.csv`. Our expected goals
score about the same as plain shot counts; both clearly beat goals alone.

```
python -m epl fetch current        # football-data.co.uk: the season in progress (all of it on a first run)
python -m epl espn current         # ESPN shot data for the season in progress
python -m epl refit-if-due         # once a season is complete: xG model, ratings, simulation spread
python -m epl ext                  # schedule, results, table, lineups, market names
python -m epl site                 # docs/premier-league/data/
python tests/test_epl.py           # checks on synthetic data
```

`epl-live.yml` runs every 20 minutes (every 10 while a match is on, each run starting the next);
`epl-update.yml` four times a day. Nothing needs maintaining by hand: promoted clubs are matched
to ESPN and Polymarket by name, and a new season is picked up from the feeds. To change the
European places (England earning a fifth Champions League place), edit `places` in
`config/epl/league.json`.

## Credits

Fonts: Jersey 15 and Archivo, both under the SIL Open Font License (`docs/assets/fonts`).
Club names and crests belong to their owners and are used only to identify the teams. This
project is not affiliated with Major League Soccer, the Premier League, their clubs, ESPN or any
prediction market.
