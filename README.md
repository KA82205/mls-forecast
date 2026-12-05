# MLS Forecast

Match-by-match win/draw/loss probabilities for Major League Soccer, a simulated playoff bracket
with title odds, team power ratings, and a live match view. Site: https://ka82205.github.io/mls-forecast/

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

**4. Playoffs: who advances.** A playoff game cannot end level, so the 90-minute draw chance is
resolved by round:

| Round | After 90 minutes level |
|---|---|
| Wild Card | Penalties |
| Round One (best of 3; higher seed hosts games 1 and 3) | Penalties, every game |
| Conference semifinals, finals, MLS Cup | 30 minutes extra time, then penalties |

Shootouts are treated as 50/50.

**5. Live win probability** (in the browser). During a match the pre-match scoring rates are
scaled to the time left and applied from the current score. A red card lowers the short-handed
side's rate by about a third and raises the opponent's by about a quarter.

## Data

| Source | Used for | Where it lands |
|---|---|---|
| [American Soccer Analysis](https://www.americansocceranalysis.com/) API | Results, xG (all shots and level-score shots), passing, goals added, 2013 onward | `data/raw/` |
| ESPN public feed | Playoff schedule and results, seeds, club names, colours and crest addresses, lineups, live match state | `data/ext/`, and read directly by the site during matches |
| League player status report | Injuries and suspensions, entered by hand | `config/availability.json` |

## Pipeline

```
pip install -r requirements.txt
python run.py fetch 2013-2026     # match history (slow the first time)
python run.py names               # club and head-coach names only (fetch does this too)
python run.py fit                 # fit parameters (train 2013-2022)
python run.py backtest            # held-out scores, calibration, ablation
python run.py ext                 # schedule, results, seeds, lineups
python run.py site                # docs/data/forecast.json for the website
```

`python run.py site` builds everything the site shows: team ratings, the bracket worked out from
the seeds and results so far, 20,000 simulations of what is left, a forecast for every upcoming
match, lineups, match notes and form. It is deterministic, so the file only changes when the
inputs do.

**Locked forecasts.** While a match is still to be played, its forecast is rewritten on every
build and stored in `data/locked.json`. Once the match kicks off the stored forecast is never
touched again; the site shows it as the pre-match forecast next to the live numbers.

### Automation

- `.github/workflows/live.yml` runs every 20 minutes and on changes to code or config: ESPN
  snapshot, site build, commit if anything changed.
- `.github/workflows/update.yml` runs four times a day: refreshes the current season's match
  history, then the same snapshot and build. Run it by hand with **refit** ticked to re-fit the
  parameters.

## Things to maintain by hand

- **`config/availability.json`**: before each round, copy the entries from the league's player
  status report, set `updated`, and list the match days it covers (US Eastern dates) in `covers`.
  Saving the file rebuilds the site.
- **`config/market.json`**: links to prediction markets. `enabled` is `false`, so no market prices
  are fetched or shown. Turn it on only with the provider's permission to republish its prices.
- **`config/conferences.json`** and the season numbers in the workflows change when the league's
  format or calendar does.

## Checking the model

`python tests/test_pipeline.py` runs the model on synthetic data with known team strengths and
checks that probabilities are valid, the home edge is recovered, draws are calibrated, and the
playoff maths matches the closed-form formulas.

The backtest's ablation table shows whether each input earns its place: the model is re-scored
without the pressure index, with goals only, and so on. The site's Model notes page shows the
held-out calibration.

## Credits

Fonts: Barlow Condensed and DM Sans, both under the SIL Open Font License (`docs/assets/fonts`).
Club names and crests belong to their owners and are used only to identify the teams. This
project is not affiliated with Major League Soccer, its clubs, ESPN or any prediction market.
