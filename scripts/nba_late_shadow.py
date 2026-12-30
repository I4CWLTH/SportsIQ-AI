"""Read-only prediction experiment: early vs fresh near-tip NBA picks.
Writes only nba-late-shadow.json; never creates tickets or changes the picker.
"""
import datetime as dt
import json
import math
import subprocess
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from zoneinfo import ZoneInfo

import nba_pilot as pilot
from predictions import fetch, instant

FILE = Path('nba-late-shadow.json')
PREDICTIONS = Path('predictions.json')
EARLY_WINDOW_MIN = 35
MIN_REMAINING = 3
UNITS = 500
VERSION = 1
MODEL = 'nba-impact-weighted-v4'
METRICS = ('injury_impact_v2', 'fatigue_v2', 'rim_size', 'matchup_advantage',
           'net_rating', 'recent_form_v2', 'shooting_efficiency', 'schedule_strength', 'market')


def now():
    return dt.datetime.now(dt.timezone.utc)


def valid_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def eligible(game, at):
    mins = (instant(game['date']) - at).total_seconds() / 60
    return game.get('state') == 'pre' and MIN_REMAINING <= mins <= EARLY_WINDOW_MIN


def same_tip(first, second):
    return instant(first) == instant(second)


def american(value):
    if isinstance(value, str):
        value = value.strip().replace('−', '-')
        if value.lower() in ('even', 'evens'):
            return 100
        try:
            value = int(value)
        except ValueError:
            return None
    return value if isinstance(value, int) and not isinstance(value, bool) and 100 <= abs(value) <= 100000 else None


def extract_quote(events, game, at):
    """Fresh named-book, two-sided pregame line; no stale archive fallback."""
    for event in events:
        if str(event.get('id')) != str(game['id']):
            continue
        try:
            comp = event['competitions'][0]
            kickoff = event.get('date') or comp['date']
            state = comp.get('status', event.get('status', {})).get('type', {}).get('state')
            if state != 'pre' or not same_tip(kickoff, game['date']) or at >= instant(kickoff):
                return None
            for quote in comp.get('odds', []):
                book = quote.get('provider', {}).get('name')
                if not isinstance(book, str) or not book.strip():
                    continue
                sides = quote.get('moneyline') or {}
                a = american(sides.get('away', {}).get('close', {}).get('odds'))
                h = american(sides.get('home', {}).get('close', {}).get('odds'))
                if a is None or h is None:
                    a = american((quote.get('awayTeamOdds') or {}).get('moneyLine'))
                    h = american((quote.get('homeTeamOdds') or {}).get('moneyLine'))
                if a is not None and h is not None:
                    return dict(at=at.isoformat(), book=book.strip(), away=a, home=h,
                                source='ESPN scoreboard')
        except (KeyError, IndexError, TypeError, ValueError):
            return None
    return None


def compact_pick(pick, recorded):
    prob = pick.get('probability')
    baseline = pick.get('baseline_probability')
    if not valid_number(prob) or not 0 <= prob <= 1 or not valid_number(baseline) or not 0 <= baseline <= 1:
        return None
    if pick.get('model_version') != MODEL:
        return None
    side = 'home' if prob >= .5 else 'away'
    if pick.get('side', side) != side:
        return None
    used = {key: value for key, value in pick.get('weighted_signals', {}).items()
            if key in METRICS and valid_number(value.get('delta'))}
    shadow_weight = pick.get('shadow_weight', 0)
    shadow_used = valid_number(shadow_weight) and shadow_weight > 0
    return dict(recorded=recorded, side=side, probability=prob,
                baseline_probability=baseline, model_version=MODEL,
                weighted_signals=used, shadow_weight=shadow_weight,
                metric_count=2 + len(used) + int(shadow_used))


def early_pick(game, picks, observed):
    row = picks.get('Basketball/pro/' + str(game['id']))
    if not row or not row.get('recorded') or row.get('result') is not None:
        return None
    # Early means frozen before the late window; never backfill after tip.
    at = instant(row['recorded'])
    tip = instant(game['date'])
    if at >= observed or (tip - at).total_seconds() <= EARLY_WINDOW_MIN * 60:
        return None
    if row.get('side') not in ('away', 'home') or row.get('team') != game[row['side']]['name']:
        return None
    if list(row.get('slate', []))[:2] != ['Basketball', 'pro']:
        return None
    return compact_pick(row, row['recorded'])


def stamp(value, baseline, at):
    return dict(value=value, baseline=baseline, at=at) if valid_number(value) else None


def refresh(game, day, archive, pool):
    """Recalculate all supported inputs from available pregame source evidence."""
    tip = instant(game['date'])
    if not eligible(game, now()):
        return None
    baseline = game.get('baselineProbability', game.get('probability'))
    if not valid_number(baseline):
        return None
    away, home = game['away'], game['home']
    try:
        reports = fetch('nba/injuries', away=str(away['id']), home=str(home['id'])).get('teams', [])
    except (OSError, ValueError, KeyError):
        reports = []
    injuries = {str(r['id']): r for r in reports}
    observed = now()
    row = pilot.snapshot(game, injuries, archive['completed'], {}, observed, pool)
    refined = pilot.refined_snapshot(game, injuries, archive['completed'], row, pool)
    rim = pilot.rim_size_snapshot(away, home, injuries, baseline, pool)
    quality = pilot.quality_snapshot(away, home, baseline, observed, pool)
    # Collect the two-sided market quote at the end, not from an old daily lines file.
    try:
        url = ('https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates='
               + day.replace('-', '') + '&limit=100')
        with urllib.request.urlopen(url, timeout=12) as response:
            events = json.load(response)['events']
        quote_at = now()
        quote = extract_quote(events, game, quote_at)
    except (OSError, ValueError, KeyError):
        quote = None
    if now() >= tip:
        return None
    if quote:
        a, h = pilot.moneyline(quote['away']), pilot.moneyline(quote['home'])
        if a and h:
            row['features']['market'] = h / (a + h) - .5
            row['odds'] = quote
    training = sorted(
        ((g['latest'], g['result']) for g in archive['games'].values()
         if g.get('result') in (0, 1) and g.get('latest') and g.get('result_at')
         and instant(g['result_at']) < observed
         and instant(g['latest']['at']) < instant(g['tip'])),
        key=lambda sample: sample[0]['at'])[-600:]
    if len(training) >= pilot.MIN_TRAIN:
        row['shadow_probability'] = pilot.estimate(pilot.fit(training, pilot.FEATURES),
                                                    pilot.vector(row, pilot.FEATURES))
    measured = now()
    if measured >= tip:
        return None
    measured_at = measured.isoformat()
    # Use only this fresh capture for the tested game. Missing data remains missing.
    row['at'] = measured_at
    entry = dict(tip=game['date'], slate=day, initial=row, latest=row,
                 refined={k: stamp(v, baseline, measured_at) for k, v in refined.items()
                          if valid_number(v)},
                 quality={k: dict(v, at=measured_at) for k, v in quality.items()},
                 weighted_latest=dict(at=measured_at, injury_impact_v2=stamp(
                     refined.get('injury_impact_v2'), baseline, measured_at),
                     rim_size=dict(rim, at=measured_at) if rim is not None else None))
    captured = now()
    if captured >= tip:
        return None
    result = subprocess.run(['node', 'scripts/apply_nba_late_shadow.mjs'],
                            input=json.dumps(dict(game=game, entry=entry, capturedAt=captured.isoformat())),
                            capture_output=True, text=True, timeout=20, check=True)
    # Recheck the actual completion time: a slow refresh must never cross tipoff.
    finished = now()
    if not (finished < tip and (tip-finished).total_seconds() <= EARLY_WINDOW_MIN*60):
        return None
    raw = json.loads(result.stdout)
    pick = compact_pick(raw, finished.isoformat())
    if pick is None:
        return None
    pick['metrics'] = raw['signals']
    pick['minutes_before_tip'] = round((tip-finished).total_seconds()/60, 2)
    # Only use contemporaneous quotes in the matched odds-adjusted simulation.
    pick['quote'] = quote if quote and (finished-instant(quote['at'])).total_seconds() <= 180 else None
    return pick


def grade(row, game, at):
    if row.get('status') not in ('pending', 'awaiting_refresh'):
        return False
    status = game.get('status', '').lower()
    if not same_tip(row['tip'], game['date']):
        row['status'] = 'rescheduled'
        return True
    if status in ('canceled', 'cancelled', 'postponed'):
        row['status'] = status
        return True
    if status.startswith('final') and at >= instant(row['tip']):
        try:
            a, h = map(int, game['score'].split(' – '))
        except (KeyError, ValueError):
            return False
        if a == h:
            row['status'] = 'draw'
            return True
        row.update(status='settled' if row.get('late') else 'missed_refresh',
                   winner='home' if h > a else 'away', scores=[a, h], settled_at=at.isoformat())
        return True
    return False


def profit_cents(line, win):
    line = american(line)
    if line is None:
        return None
    if not win:
        return -UNITS * 100
    hundred = Decimal(UNITS * 100)
    gain = hundred * Decimal(line) / 100 if line > 0 else hundred * 100 / abs(line)
    return int(gain.quantize(Decimal('1'), rounding=ROUND_HALF_UP))


def summarize(rows):
    rows = list(rows)
    paired = [row for row in rows if row.get('status') == 'settled' and row.get('late')]
    matched = [row for row in paired if row['late'].get('quote')]
    # Build identical cohorts: both strategies scored on exactly the same games.
    out = dict(eligible=len(rows), paired_settled=len(paired), quoted_paired=len(matched),
               pending=sum(r.get('status') in ('pending', 'awaiting_refresh') for r in rows),
               captured=sum(bool(r.get('late')) for r in rows),
               missed_refresh=sum(r.get('status') == 'missed_refresh' for r in rows),
               excluded=sum(r.get('status') in ('rescheduled','postponed','canceled','cancelled','draw') for r in rows))
    for phase in ('early', 'late'):
        correct = sum(r[phase]['side'] == r['winner'] for r in paired)
        count = len(paired)
        pnl_cents = sum(profit_cents(r['late']['quote'][r[phase]['side']], r[phase]['side'] == r['winner'])
                        for r in matched)
        out[phase] = dict(wins=correct, losses=count-correct,
                          accuracy=round(correct/count*100, 2) if count else None,
                          average_metrics=round(sum(r[phase]['metric_count'] for r in paired)/count, 2) if count else None,
                          all_12=sum(r[phase]['metric_count'] == 12 for r in paired),
                          input_participation=dict(team_strength=count, home_court=count,
                              ai_model=sum(r[phase]['shadow_weight'] > 0 for r in paired),
                              **{key:sum(key in r[phase]['weighted_signals'] for r in paired) for key in METRICS}),
                          fixed_pnl=UNITS*(2*correct-count),
                          common_late_quote_pnl=round(pnl_cents/100, 2),
                          common_late_quote_roi=round(pnl_cents/(len(matched)*UNITS*100)*100, 2) if matched else None)
    out['comparison'] = dict(
        accuracy_pp=round(out['late']['accuracy']-out['early']['accuracy'], 2) if paired else None,
        average_metrics_delta=round(out['late']['average_metrics']-out['early']['average_metrics'], 2) if paired else None,
        fixed_pnl_delta=out['late']['fixed_pnl']-out['early']['fixed_pnl'],
        common_late_quote_pnl_delta=round(out['late']['common_late_quote_pnl']-out['early']['common_late_quote_pnl'], 2),
        changed_picks=sum(r['early']['side'] != r['late']['side'] for r in paired))
    return out


def main():
    data = json.loads(FILE.read_text()) if FILE.exists() else dict(schema_version=VERSION, games={})
    picks = json.loads(PREDICTIONS.read_text())
    archive = json.loads(pilot.ARCHIVE.read_text())
    rows = data['games']
    original = json.dumps(rows, sort_keys=True)
    today = now().astimezone(ZoneInfo('America/Detroit')).date().isoformat()
    dates = {today} | {r['slate'] for r in rows.values() if r['status'] in ('pending', 'awaiting_refresh')}
    with ThreadPoolExecutor(max_workers=4) as pool:
        for day in sorted(dates):
            try:
                games = fetch('games', sport='Basketball', level='pro', date=day)['games']
            except (OSError, ValueError, KeyError) as err:
                print(f'Slate {day} unavailable: {err}')
                continue
            for game in games:
                key = str(game['id'])
                observed = now()
                row = rows.get(key)
                if row and grade(row, game, observed):
                    continue
                if row is None and day == today and game.get('state') == 'pre' and observed < instant(game['date']):
                    early = early_pick(game, picks, observed)
                    if early:
                        row = rows[key] = dict(slate=day, tip=game['date'], away=game['away']['name'],
                                               home=game['home']['name'], early=early, status='awaiting_refresh')
                if not row or row['status'] != 'awaiting_refresh' or not eligible(game, observed):
                    continue
                try:
                    late = refresh(game, day, archive, pool)
                    if late:
                        row.update(late=late, status='pending')
                        print(f'{key}: {row["early"]["metric_count"]} -> {late["metric_count"]} inputs, '
                              f'{late["minutes_before_tip"]} minutes before tip')
                except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as err:
                    print(f'{key}: refresh unavailable ({type(err).__name__}); retry only before tip')
    if json.dumps(rows, sort_keys=True) != original or not FILE.exists():
        days = sorted({r['slate'] for r in rows.values()})
        data['summary'] = dict(overall=summarize(rows.values()),
                               by_date={day: summarize(r for r in rows.values() if r['slate'] == day) for day in days})
        data['updated_at'] = now().isoformat()
        FILE.write_text(json.dumps(data, sort_keys=True, indent=2)+'\n')
    print(json.dumps(data.get('summary', {}).get('overall', summarize([])), indent=2))


if __name__ == '__main__':
    main()
