# MLS Forecast Model

Match-by-match win/draw/loss probabilities for Major League Soccer, season simulations, and
MLS Cup Playoffs odds, built on expected goals and a per-match pressure index.

## How it works

**1. Match performance (pressure index).** After every match each team gets a performance score
in goal units:

- **Expected goals**, with shots taken while the score was level counted in full and shots taken
  while ahead or behind discounted (trailing teams pile on low-value shots; leading teams sit back).
- **A share of actual goals**, because finishing and goalkeeping are partly skill.
- **Buildup goals added (g+)**: the value a team created by passing, dribbling and receiving,
  above the league average. This captures sustained pressure that never turned into shots.

**2. Team ratings.** Every team has an attack and a defence rating. Before a match the model
expects `exp(league level + home edge + attack - opponent defence)` goals for each side; after
it, both ratings move toward what the performance score says. Ratings carry over between seasons
only partly (MLS parity and roster churn), and expansion teams start below average.

**3. Win/draw/loss.** Expected goals feed a Dixon-Coles scoreline model, which corrects plain
Poisson's tendency to under-predict 0-0 and 1-1 draws. Every parameter is fit on past seasons by
minimising out-of-sample prediction error, and the model is checked for calibration: in games
it gives a 25% draw chance, about 25% should end level.

**4. Playoffs: who advances.** A playoff game cannot end level, so the 90-minute draw chance is
resolved by round:

| Round | After 90 minutes level |
|---|---|
| Wild Card | Penalties |
| Round One (best of 3; higher seed hosts games 1 and 3) | Penalties, every game |
| Conference semifinals, finals, MLS Cup | 30 minutes extra time, then penalties |

Shootouts are treated as 50/50.

## Data

[American Soccer Analysis](https://www.americansocceranalysis.com/) public API: game results,
team xG (all shots and level-score shots), team passing, and player goals added summed to teams.
MLS coverage starts in 2013.

## Usage

```
pip install -r requirements.txt
python run.py fetch 2013-2026     # download history
python run.py fit                 # fit parameters (train 2013-2022)
python run.py backtest            # held-out scores, calibration, ablation
python run.py forecast 2026 --bracket config/bracket_2026.json
```

Outputs go to `output/`. The GitHub Actions workflow refreshes the current season and forecast
daily; run it manually with **refit** checked to rebuild from full history.

`config/conferences.json` holds conference membership and `config/bracket_2026.json` the playoff
seeds and results so far; both are inputs, so format changes (such as the 2027 move to a
summer-to-spring calendar) only need config edits.

## Checking the model

`python tests/test_pipeline.py` runs the full pipeline on synthetic data with known team
strengths and checks that probabilities are valid, the home edge is recovered, draws are
calibrated, and the playoff maths matches the closed-form formulas.

The backtest's ablation table shows whether each input earns its place: the model is re-scored
without the pressure index, without the game-state discount, with goals only, and so on. Inputs
that do not improve held-out accuracy are dropped.
