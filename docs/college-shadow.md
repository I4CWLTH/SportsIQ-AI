# College basketball paired prediction pilot

This is an isolated, paper-only forward evaluation beginning with games on the
December 21, 2026 Eastern Time slate. The existing SportsIQ college prediction
model (season record and neutral-aware home/away factor), original prediction
archive, practice accounts, and NBA model remain unchanged.

The pilot freezes both the two-input baseline and a separate twelve-signal
enhanced probability for each eligible matchup before tip-off. Baselines are
sampled directly from the existing pregame model at the timestamp recorded in
the pilot; this is a same-game prospective comparison, not a reconstruction of
older archived predictions. The official archived pick can have been recorded
earlier. The enhanced observation time is separately stored; both timestamps
must precede the game. No postgame data enters a prediction.

The ten experimental signals are college-specific and provisionally weighted:
reported injury production loss, form, fatigue, paired market quote, roster
interior height, style matchup, net rating, opponent strength, shooting
efficiency and a chronological college historical Elo model. The height metric
uses roster height, not verified playing time; injury coverage can be incomplete.
Schedule and efficiency inputs use only sufficiently old completed games.
Unavailable values never create an edge. Group caps and a 12-point total cap
reduce correlated overconfidence; the baseline record/home edge is not added
again. A snapshot requires at least three additional available signals.
Coverage is reported individually; no metric is assumed validated.

The separate GitHub Actions workflow captures up to eight eligible pregame
matchups per run, prioritizing the closest tip-off. It stops collecting when
100 valid graded plus pending cases are present; canceled/drawn cases are
excluded and replaced. The report compares the same games, correct picks,
accuracy, Brier loss, changed picks, beneficial/harmful flips, and per-metric
availability. No automatic promotion occurs at 100. Neither official picks
nor actual or simulated wagers are changed. No historical records are relabeled.
