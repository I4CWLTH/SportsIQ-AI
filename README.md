# SportsIQ AI

Public sports intelligence website. Version 0.1 is a preview; verified schedules and statistical predictions will be integrated later.

## NBA prediction pilot

The prediction workflow also runs `python3 scripts/nba_pilot.py` and saves
`nba-pilot.json`. It captures initial and latest observed pregame snapshots,
including the baseline estimate, season records, recent scoring margins,
reported absences and scoring leaders, venue status, rest, and timestamped
moneylines when available. The latest snapshot is the last successful capture
before tipoff and may precede late lineup news.

The pilot compares regularized logistic regression with and without the
market against the current rule and the no-vig moneyline on matching games.
Each walk-forward run requires 100 earlier graded games and reports accuracy
and Brier score over up to 45 recent evaluation dates. Missing features remain
null in snapshots. The models use zero as the neutral value during fitting.
The initial availability feature measures reported absent scoring leaders. Refined
injury, form, fatigue, rim size, and team-quality signals are separately qualified.
The NBA live API and scheduled saved-pick job share the same adaptive engine.
A fixed 10% trained-model blend is enabled only with at least 25 graded pregame
snapshots, better Brier score and no reduction in winner accuracy. NBA impact-weighted v2 activates provisional High (3), Medium (2), Low (1) tiers in
practice predictions now. High: replacement-adjusted injury impact, rest/road
load and minutes-weighted interior size; medium: matchup, net rating and recent
form; low: shooting, schedule strength and qualified market. Actual influence
scales with measured advantage, not merely the tier. Correlated signals share
group caps; total correction is limited to 12 percentage points and missing or
stale measurements contribute zero. The designated-away history is a road-load
proxy, not measured miles. Qualification remains tracked separately; original
pilot snapshots are frozen, while injury/size refresh separately as reports
change. Model version and applied contributions are recorded with new picks.
These provisional weights are not validated probabilities or proof of profit.
The baseline remains the fallback. The
scheduled job applies the latest local archive before freezing new picks and
records model provenance; existing saved picks are never rewritten.


## NBA late-prediction shadow comparison (practice only)

The independent [NBA late shadow workflow](.github/workflows/nba-late-shadow.yml)
checks every 15 minutes, aiming to start a fresh capture 3–35 minutes before
scheduled tipoff. GitHub scheduler delays and data-provider latency can reduce
coverage; the actual minutes before tip are recorded, and no capture is accepted
after tip. An initial pick frozen before the window is retained unchanged.
The experiment refreshes the NBA baseline, injury and height measurements, rest
and form, quality metrics, and a fresh two-sided market quote where available.
It applies the existing impact-weighted model, without modifying its weights
or qualification rules. Missing measurements are never invented; neutral
signals can legitimately contribute zero.

Results are saved independently in [nba-late-shadow.json](nba-late-shadow.json).
Daily and cumulative summaries compare only paired settled games: wins/losses,
accuracy, average contributing inputs (of 12), counts of all 12, participation
by input, changed picks, fixed payout simulation at 500 units per game, and
odds-adjusted P&L and ROI using the **same late quote** for both picks where
available. This last comparison isolates selection changes; it is not a
claim about what historic early prices would have paid. Missed captures,
pending games, reschedules, and matched odds coverage are reported separately.
No new bets or practice tickets are created. The existing production picker,
early archive, existing practice ledger, and staking behavior are untouched.
