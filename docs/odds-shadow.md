# Odds-adjusted practice ledger design (NBA, phase 1)

## Objective
Measure realistic moneyline paper payouts independently of the ongoing NBA metric pilot. Keep the existing fixed-payout practice ledger, saved predictions, automated ticket selection and qualification policy unchanged. No real wagers, sportsbook accounts, new credentials or subscription purchases.

## Implementation
1. On successful existing NBA scoreboard reads, extract a named bookmaker's first valid two-sided American moneyline from the existing ESPN pregame feed. Record local observation time and matching competition ID/tip. No new provider calls or changes to the predictor payload.
2. For new automatic NBA practice tickets only, freeze the quote contemporaneously with simulated placement (max three minutes old, never after placement or tipoff). Also retain the existing saved-pick time, model name, probability, qualified signals, blend weight, any known exact model version, and deterministic prediction fingerprint. A provider observation timestamp is not a guarantee of sportsbook executability. The original prediction may have been made before the simulated placement; the two timestamps are kept distinct.
3. Store versioned shadow metadata in the new ticket's existing JSONB document. Preserve pre-existing tickets and balance logic; no schema migration or historical repricing. No usable quote means the original paper ticket still proceeds and the shadow marks unavailable.
4. Grade both fixed and odds-adjusted results against the same verified final result. American moneyline profit: positive line = stake × line/100; negative line = stake × 100/abs(line); loss = negative stake; push = zero. Round each payout to cents.
5. In the authenticated Practice Bets panel, report matched-cohort fixed and odds-adjusted settled net, settled-stake ROI, quote coverage, pending count and recent frozen lines. The comparison excludes missing quotes, historical tickets, manual bets, imports and cancellations. The shadow is a paired performance comparison, not a second independently funded bankroll. Never invent a price.
6. Regression check: test price validation, both odds signs, timestamps, missing/late/mismatched quotes, pending outcomes, imports/cancellations, matched cohort and unchanged input. Run existing integration checks plus new unit tests before deployment. Verify production deploy and first newly placed quote/settlement once real pregame odds are available.

## Rollback and monitoring
Remove the capture and display integration by reverting the feature commit if necessary; original practice balances and historical outcomes remain intact. Keep shadow metadata already captured. Monitor quote coverage; do not infer or substitute prices when ESPN has no quote. Exact model code version is unavailable on older saved-pick records, so store provenance and fingerprint rather than inventing versions. More sports and paid providers remain out of scope pending evidence and approval.
