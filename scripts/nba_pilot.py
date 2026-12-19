"""Capture pregame NBA features and score a shadow model in chronological order."""
import datetime as dt
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import json
import math
from pathlib import Path
from zoneinfo import ZoneInfo

from predictions import fetch, instant

ARCHIVE = Path('nba-pilot.json')
FEATURES = ('strength', 'form', 'availability', 'home_court', 'rest')
MIN_TRAIN = 100
RIM_SIZE_TARGET = 100


def estimate(weights, features):
    score = sum(weight * value for weight, value in zip(weights, features))
    return 1 / (1 + math.exp(-max(-35, min(35, score))))


def fit(rows, fields):
    weights = [0.] * (len(fields) + 1)
    inputs = [(vector(row, fields), target) for row, target in rows]
    for _ in range(160):
        gradient = [0.] * len(weights)
        for values, target in inputs:
            error = estimate(weights, values) - target
            for i, value in enumerate(values):
                gradient[i] += error * value
        for i in range(len(weights)):
            weights[i] -= .6 * (gradient[i] / len(inputs) + (.025 * weights[i] if i else 0))
    return weights


def vector(row, fields):
    return [1.] + [row['features'].get(key) or 0. for key in fields]


def moneyline(value):
    try:
        number = int(str(value).replace('−', '-'))
    except (ValueError, TypeError):
        return None
    if abs(number) < 100:
        return None
    return 100 / (number + 100) if number > 0 else -number / (100 - number)


def report(games, phase):
    samples = sorted(
        ((game, game[phase]) for game in games.values()
         if game.get('result') is not None and phase in game and game[phase].get('baseline') is not None),
        key=lambda pair: pair[1]['at'],
    )
    scores = {}
    for day in sorted({row['at'][:10] for _, row in samples})[-45:]:
        training = [(row, game['result']) for game, row in samples
                    if game['result_at'][:10] < day][-600:]
        if len(training) < MIN_TRAIN:
            continue
        model = fit(training, FEATURES)
        market_training = [(row, target) for row, target in training if row['features'].get('market') is not None]
        market_model = fit(market_training, (*FEATURES, 'market')) if len(market_training) >= MIN_TRAIN else None
        for game, row in samples:
            if row['at'][:10] != day:
                continue
            target = game['result']
            base = row['baseline']
            pilot = estimate(model, vector(row, FEATURES))
            predictions = {'baseline': base, 'pilot': pilot}
            market = row['features'].get('market')
            if market_model and market is not None:
                predictions.update(market_matched_baseline=base, market_matched_pilot=pilot,
                                   market_only=.5 + market,
                                   pilot_with_market=estimate(market_model, vector(row, (*FEATURES, 'market'))))
            for name, probability in predictions.items():
                count, correct, error = scores.get(name, (0, 0, 0.))
                scores[name] = (count + 1, correct + int((probability >= .5) == target),
                                error + (probability - target) ** 2)
    return {name: dict(games=count, accuracy=round(correct/count, 4), brier=round(error/count, 4))
            for name, (count, correct, error) in scores.items()}


def record_rate(text):
    try:
        wins, losses = map(int, text.split('-')[:2])
        return (wins + 2) / (wins + losses + 4)
    except (AttributeError, ValueError):
        return None


def difference(home, away):
    return home - away if home is not None and away is not None else None


def team_history(team_id, completed, now):
    prior = sorted((g for g in completed.values() if instant(g['result_at']) < now and team_id in g['teams']),
                   key=lambda g: g['tip'], reverse=True)[:10]
    if not prior:
        return None, None
    points = [(g['scores'][g['teams'].index(team_id)], g['scores'][1-g['teams'].index(team_id)]) for g in prior]
    weights = [0.84 ** i for i in range(len(points))]
    margin = sum(w*(scored-allowed) for w, (scored, allowed) in zip(weights, points))/sum(weights)
    elapsed = (now-instant(prior[0]['tip'])).total_seconds()/86400
    return margin/20, min(elapsed, 5)/5


def player_name(value):
    return ''.join(char for char in value.casefold() if char.isalnum())


@lru_cache(maxsize=30)
def roster(team_id):
    return fetch('nba/roster', team=team_id)['players']


@lru_cache(maxsize=512)
def player_points(player_id):
    stats = fetch('nba/player-stats', player=player_id)['stats']
    values = {stat['label']: stat['value'] for stat in stats}
    if 'GP' not in values or 'PTS' not in values or float(values['GP']) <= 0:
        return None
    points = float(values['PTS'])
    return points if math.isfinite(points) and 0 <= points <= 100 else None


@lru_cache(maxsize=512)
def player_minutes(player_id):
    stats = fetch('nba/player-stats', player=player_id)['stats']
    values = {stat['label']: stat['value'] for stat in stats}
    if float(values.get('GP', 0)) <= 0:
        return None
    minutes = float(values['MIN'])
    return minutes if math.isfinite(minutes) and 0 < minutes <= 48 else None


def interior_height(team, report):
    if not report or not report.get('available'):
        return None
    out = [player for player in report.get('players', []) if player.get('out')]
    absent_ids = {str(player.get('athleteId') or '') for player in out}
    absent_names = {player_name(player['name']) for player in out}
    weighted_height = total_minutes = center_minutes = 0.
    try:
        for player in roster(str(team['id'])):
            position = player.get('position', '').upper()
            if position not in {'C', 'C-F', 'F-C', 'PF', 'F'}:
                continue
            if not player.get('id') or player['id'] in absent_ids or player_name(player['name']) in absent_names:
                continue
            height = player.get('heightInches')
            minutes = player_minutes(player['id'])
            if not minutes or not isinstance(height, (int, float)) or not 65 <= height <= 95:
                continue
            weighted_height += height * minutes
            total_minutes += minutes
            if 'C' in position:
                center_minutes += minutes
    except (OSError, KeyError, TypeError, ValueError):
        return None
    if total_minutes < 48 or center_minutes < 12:
        return None
    return round(weighted_height / total_minutes, 2)


def rim_size_snapshot(away, home, injuries, baseline, pool):
    if baseline is None:
        return None
    away_height, home_height = pool.map(
        lambda team: interior_height(team, injuries.get(str(team['id']))), (away, home)
    )
    if away_height is None or home_height is None:
        return None
    # Freeze a modest hypothesis before evaluating: 1 point per inch, capped at 3.
    adjustment = max(-.03, min(.03, (home_height - away_height) * .01))
    return dict(matchup=dict(away=away_height, home=home_height), baseline=baseline,
                with_size=max(0., min(1., baseline + adjustment)))


def rim_size_report(games):
    samples = sorted(
        (game for game in games.values()
         if game.get('result') is not None and game.get('rim_size')),
        key=lambda game: game['rim_size']['at'],
    )[:RIM_SIZE_TARGET]
    result = dict(games=len(samples), target=RIM_SIZE_TARGET)
    if samples:
        for key in ('baseline', 'with_size'):
            values = [(game['rim_size'][key], game['result']) for game in samples]
            result[key] = dict(
                accuracy=round(sum((p >= .5) == target for p, target in values) / len(values), 4),
                brier=round(sum((p - target) ** 2 for p, target in values) / len(values), 4),
            )
    return result


def unavailable_output(team, report):
    if not report or not report.get('available'):
        return None
    out = [player for player in report.get('players', []) if player.get('out')]
    if not out:
        return 0.
    try:
        players = roster(str(team['id']))
        names = {player_name(p['name']): p['id'] for p in players if p.get('id')}
        ids = set(names.values())
        absent_ids = set()
        for player in out:
            player_id = player.get('athleteId')
            if player_id:
                if player_id in ids:
                    absent_ids.add(player_id)
            elif (match := names.get(player_name(player['name']))):
                absent_ids.add(match)
        if not absent_ids:
            return None
        points = [player_points(player_id) for player_id in sorted(absent_ids)]
    except (OSError, KeyError, TypeError, ValueError):
        return None
    return sum(points)/30 if all(value is not None for value in points) else None


def snapshot(game, reports, completed, odds, now, pool):
    away, home = game['away'], game['home']
    away_form, away_rest = team_history(str(away['id']), completed, now)
    home_form, home_rest = team_history(str(home['id']), completed, now)
    away_line, home_line = moneyline(odds.get('away')), moneyline(odds.get('home'))
    market = home_line/(home_line + away_line)-.5 if away_line and home_line else None
    availability = list(pool.map(
        lambda team: unavailable_output(team, reports.get(str(team['id']))), (away, home)
    ))
    features = dict(
        strength=difference(record_rate(home['record']), record_rate(away['record'])),
        form=difference(home_form, away_form),
        availability=difference(*availability),
        home_court=None if game.get('neutralSite') is None else float(not game['neutralSite']),
        rest=difference(home_rest, away_rest), market=market,
    )
    return dict(at=now.isoformat(), baseline=game.get('baselineProbability', game['probability']), features=features,
                odds=odds, teams=[away,home],
                injury_reports=[reports.get(str(team['id'])) for team in (away,home)])


# Independent, frozen pregame efficiency pilots. Missing inputs never become zero.
QUALITY_FIELDS = ('net_rating', 'schedule_strength', 'shooting_efficiency', 'matchup_advantage')

@lru_cache(maxsize=512)
def espn_json(path):
    import urllib.request
    with urllib.request.urlopen('https://site.api.espn.com/apis/site/v2/sports/basketball/nba/' + path, timeout=12) as response:
        return json.load(response)

@lru_cache(maxsize=64)
def season_schedule(team, season):
    return espn_json(f'teams/{team}/schedule?season={season}')['events']

def prior_games(team, season, cutoff):
    rows = []
    for event in season_schedule(team, season):
        comp = event['competitions'][0]
        if not comp['status']['type'].get('completed') or instant(comp.get('date', event['date'])) >= cutoff:
            continue
        sides = comp['competitors']
        if len(sides) != 2:
            continue
        ids = [str(s['team']['id']) for s in sides]
        if team not in ids:
            continue
        scores = [float(s['score']['value'] if isinstance(s['score'], dict) else s['score']) for s in sides]
        i = ids.index(team)
        rows.append((instant(comp.get('date', event['date'])), str(event['id']), ids[1-i], scores[i] > scores[1-i]))
    return sorted(rows, reverse=True)

@lru_cache(maxsize=512)
def box_totals(event):
    data = espn_json('summary?event=' + event)
    result = {}
    for team in data['boxscore']['teams']:
        stats = {s['name']: s['displayValue'] for s in team['statistics']}
        def pair(key):
            a, b = stats[key].split('-')
            return float(a), float(b)
        fgm, fga = pair('fieldGoalsMade-fieldGoalsAttempted')
        threes, _ = pair('threePointFieldGoalsMade-threePointFieldGoalsAttempted')
        ftm, fta = pair('freeThrowsMade-freeThrowsAttempted')
        orb = float(stats['offensiveRebounds'])
        tov = float(stats['totalTurnovers'] if 'totalTurnovers' in stats else stats['turnovers'])
        result[str(team['team']['id'])] = (2*fgm + threes + ftm, fga + .44*fta - orb + tov, fgm, threes, fga)
    return result

def team_quality(team, season, cutoff):
    output = {}
    try:
        history = prior_games(team, season, cutoff)
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        return output
    recent = history[:10]
    if len(recent) < 5:
        return output
    try:
        rates = []
        for _, _, opponent, _ in recent:
            other = [g for g in prior_games(opponent, season, cutoff) if g[2] != team]
            if len(other) < 5:
                break
            rates.append(sum(g[3] for g in other)/len(other))
        if len(rates) == len(recent):
            output['schedule_strength'] = 100*sum(rates)/len(rates)
    except (OSError, ValueError, KeyError, TypeError, IndexError):
        pass
    totals = [0.]*5
    count = 0
    for _, event, opponent, _ in recent:
        try:
            box = box_totals(event)
            own, other = box[team], box[opponent]
            possession = (own[1]+other[1])/2
            if possession <= 0 or own[4] <= 0:
                continue
            for i, v in enumerate((own[0]-other[0], possession, own[2], own[3], own[4])):
                totals[i] += v
            count += 1
        except (OSError, ValueError, KeyError, TypeError, IndexError):
            continue
    if count >= 5 and count == len(recent):
        output['net_rating'] = 100*totals[0]/totals[1]
        output['shooting_efficiency'] = 100*(totals[2]+.5*totals[3])/totals[4]
    return output

def historical_form(team, season, cutoff):
    """Use completed ESPN season games rather than requiring the short pilot archive."""
    try:
        # A conservative buffer excludes games that may still have been in progress.
        recent = prior_games(team, season, cutoff - dt.timedelta(hours=4))[:10]
        if len(recent) < 5:
            return None
        margins, weights = [], []
        for i, (played, event, opponent, _) in enumerate(recent):
            previous = [g for g in prior_games(opponent, season, played - dt.timedelta(hours=4))
                        if g[2] != team]
            if len(previous) < 3:
                return None
            rate = (sum(g[3] for g in previous) + 2) / (len(previous) + 4)
            box = box_totals(event)
            margins.append(box[team][0] - box[opponent][0] + 10 * (rate - .5))
            weights.append(.84 ** i)
        return sum(m*w for m,w in zip(margins,weights)) / sum(weights) / 20
    except (OSError, KeyError, TypeError, ValueError, IndexError, ZeroDivisionError):
        return None


def style_profile(team, season, cutoff):
    """Recent offense and opponent allowance: paint, perimeter and rebounding."""
    try:
        recent = prior_games(team, season, cutoff - dt.timedelta(hours=4))[:10]
        if len(recent) < 5:
            return None
        profiles = []
        for _, event, opponent, _ in recent:
            data = espn_json('summary?event=' + event)
            stats = {str(t['team']['id']): {x['name']: x['displayValue'] for x in t['statistics']}
                     for t in data['boxscore']['teams']}
            own, other = stats[team], stats[opponent]
            box = box_totals(event)
            poss = (box[team][1] + box[opponent][1]) / 2
            if poss <= 0:
                return None
            def values(a, b, side):
                paint = float(a['pointsInPaint'])
                threes = box[side][3]
                orb = float(a['offensiveRebounds'])
                drb = float(b['defensiveRebounds'])
                if orb + drb <= 0:
                    raise ValueError('missing rebound opportunities')
                return (100 * paint / poss, 300 * threes / poss, 100 * orb / (orb + drb))
            profiles.append(values(own, other, team) + values(other, own, opponent))
        return tuple(sum(row[i] for row in profiles) / len(profiles) for i in range(6))
    except (OSError, KeyError, TypeError, ValueError, IndexError, ZeroDivisionError):
        return None


def matchup_sample(away, home, baseline, cutoff, pool):
    season = cutoff.year + int(cutoff.month >= 7)
    a, h = pool.map(lambda team: style_profile(str(team['id']), season, cutoff), (away, home))
    if a is None or h is None:
        return None
    # Compare each offense to its specific opponent's defensive allowance.
    away_expected = [(a[i] + h[i+3]) / 2 for i in range(3)]
    home_expected = [(h[i] + a[i+3]) / 2 for i in range(3)]
    gap = sum(x-y for x,y in zip(home_expected, away_expected)) / 3
    return dict(matchup=dict(away=round(sum(away_expected)/3,2), home=round(sum(home_expected)/3,2)),
                components=dict(paint=round(home_expected[0]-away_expected[0],2),
                                perimeter=round(home_expected[1]-away_expected[1],2),
                                rebounding=round(home_expected[2]-away_expected[2],2)),
                baseline=baseline, adjusted=max(0.,min(1.,baseline+max(-.05,min(.05,gap*.005)))))


def quality_snapshot(away, home, baseline, cutoff, pool):
    if baseline is None:
        return {}
    season = cutoff.year + int(cutoff.month >= 7)
    a, h = pool.map(lambda team: team_quality(str(team['id']), season, cutoff), (away, home))
    output = {}
    for key in QUALITY_FIELDS:
        if key not in a or key not in h:
            continue
        gap = h[key]-a[key]
        # Fixed exploratory adjustments, not production weights.
        scale = .002 if key == 'schedule_strength' else .005
        output[key] = dict(matchup=dict(away=round(a[key],2),home=round(h[key],2)),
                           baseline=baseline, adjusted=max(0.,min(1.,baseline+max(-.05,min(.05,gap*scale)))))
    matchup = matchup_sample(away, home, baseline, cutoff, pool)
    if matchup is not None:
        output['matchup_advantage'] = matchup
    return output

def quality_report(games):
    result = {}
    for key in QUALITY_FIELDS:
        rows = sorted((g for g in games.values() if g.get('result') is not None and key in g.get('quality', {})),
                      key=lambda g:g['quality'][key]['at'])[:100]
        summary = dict(games=len(rows),target=100)
        if rows:
            for label in ('baseline','adjusted'):
                pairs = [(g['quality'][key][label],g['result']) for g in rows]
                summary[label] = dict(accuracy=round(sum((p>=.5)==y for p,y in pairs)/len(pairs),4),
                                      brier=round(sum((p-y)**2 for p,y in pairs)/len(pairs),4))
        result[key] = summary
    return result

# Qualification uses paired, frozen baseline/candidate predictions, never final-game inputs.
# The first 100 observations qualify; every 50 new observations trigger a rolling review.
ADAPTIVE_KEYS = ('injury_impact_v2','recent_form_v2','fatigue_v2','market','rim_size',*QUALITY_FIELDS)

# Versioned refined signals: do not mix old and new measurement definitions.
@lru_cache(maxsize=512)
def impact_stats(player_id):
    values = {s['label']: s['value'] for s in fetch('nba/player-stats', player=player_id)['stats']}
    if float(values.get('GP', 0)) <= 0:
        return None
    minutes, pts, reb, stl, blk = [float(values[k]) for k in ('MIN','PTS','REB','STL','BLK')]
    if not all(math.isfinite(x) and x >= 0 for x in (minutes,pts,reb,stl,blk)) or not 0 < minutes <= 48:
        return None
    return minutes, (pts + .7*reb + 1.5*stl + 1.5*blk)/minutes

def refined_absence(team, report):
    if not report or not report.get('available'):
        return None
    out = [p for p in report.get('players', []) if p.get('out')]
    if not out:
        return 0.
    try:
        players = roster(str(team['id']))
        absent = {str(p.get('athleteId') or '') for p in out} - {''}
        names = {player_name(p['name']) for p in out}
        missing = [p for p in players if str(p.get('id')) in absent or player_name(p['name']) in names]
        if len(missing) != len(out):
            return None
        available = [p for p in players if p not in missing and p.get('id')]
        total = 0.
        for p in missing:
            stats = impact_stats(p['id'])
            if stats is None:
                return None
            minutes, rate = stats
            peers = [impact_stats(q['id']) for q in available if q.get('position') == p.get('position')]
            peers = sorted((x for x in peers if x and x[0] >= 8), key=lambda x:x[0], reverse=True)
            if not peers:
                return None
            replacement = sum(x[0]*x[1] for x in peers[:2])/sum(x[0] for x in peers[:2])
            total += minutes*max(0.,rate-replacement)
        return total/30
    except (OSError, KeyError, TypeError, ValueError, ZeroDivisionError):
        return None

def refined_history(team, completed, now, tip):
    prior = sorted((g for g in completed.values() if instant(g['result_at']) < now and team in g['teams']),
                   key=lambda g:g['tip'], reverse=True)[:10]
    form = fatigue = None
    if len(prior) >= 5:
        margins, weights = [], []
        for i,g in enumerate(prior):
            idx = g['teams'].index(team)
            opponent = g['teams'][1-idx]
            past = [x for x in completed.values() if opponent in x['teams'] and team not in x['teams']
                    and instant(x['result_at']) < instant(g['tip'])]
            if len(past) < 3:
                break
            wins = sum(x['scores'][x['teams'].index(opponent)] > x['scores'][1-x['teams'].index(opponent)] for x in past)
            rate = (wins+2)/(len(past)+4)
            margins.append(g['scores'][idx]-g['scores'][1-idx]+10*(rate-.5))
            weights.append(.84**i)
        if len(margins)==len(prior):
            form = sum(a*b for a,b in zip(margins,weights))/sum(weights)/20
    if prior:
        hours = (tip-instant(prior[0]['tip'])).total_seconds()/3600
        if hours >= 0:
            load = sum(0 <= (tip-instant(g['tip'])).total_seconds() <= 72*3600 for g in prior)
            fatigue = min(hours/24,4)/4 - .2*int(hours<30) - .1*max(0,load-1)
    return form, fatigue

def refined_snapshot(game, injuries, completed, row, pool):
    away,home = game['away'],game['home']
    now,tip = instant(row['at']),instant(game['date'])
    a,h = [refined_history(str(t['id']),completed,now,tip) for t in (away,home)]
    # Use season history for both sides, with the original archive as a fallback.
    season = now.year + int(now.month >= 7)
    away_form, home_form = pool.map(lambda t: historical_form(str(t['id']), season, now), (away,home))
    form = difference(home_form, away_form)
    if form is None:
        form = difference(h[0], a[0])
    absence = list(pool.map(lambda t: refined_absence(t,injuries.get(str(t['id']))), (away,home)))
    return dict(injury_impact_v2=difference(*absence), recent_form_v2=form,
                fatigue_v2=difference(h[1],a[1]))

def adaptive_adjustments(entry):
    row = entry.get('initial', {})
    f = row.get('features', {})
    base = row.get('baseline')
    if base is None:
        return {}
    out = {}
    def add(key, delta, baseline=base):
        if delta is not None and math.isfinite(delta):
            out[key] = (baseline, max(-.05,min(.05,delta)))
    for key, scale in (('injury_impact_v2',.05),('recent_form_v2',.04),('fatigue_v2',.02)):
        sample = entry.get('refined', {}).get(key)
        if sample and instant(sample['at']) < instant(entry['tip']):
            add(key,scale*sample['value'],sample['baseline'])
    market_row = row if f.get('market') is not None else entry.get('latest', {})
    market = market_row.get('features', {}).get('market')
    market_base = market_row.get('baseline')
    if market is not None and market_base is not None and market_row.get('at') and instant(market_row['at']) < instant(entry['tip']):
        add('market', .25*(.5+market-market_base), market_base)
    rim = entry.get('rim_size')
    if rim and rim.get('at') and instant(rim['at']) < instant(entry['tip']):
        add('rim_size', rim['with_size']-rim['baseline'], rim['baseline'])
    for key, sample in entry.get('quality', {}).items():
        if key in QUALITY_FIELDS and sample.get('at') and instant(sample['at']) < instant(entry['tip']):
            add(key, sample['adjusted']-sample['baseline'], sample['baseline'])
    return out

def adaptive_policy(games):
    output = {}
    for key in ADAPTIVE_KEYS:
        samples = []
        for entry in games.values():
            if entry.get('result') is None or not entry.get('result_at'):
                continue
            pair = adaptive_adjustments(entry).get(key)
            if pair:
                samples.append((entry['result_at'],pair,entry['result']))
        samples.sort(key=lambda row:row[0])
        n = len(samples)
        checkpoint = n//50*50 if n >= 100 else 0
        window = samples[max(0,checkpoint-200):checkpoint]
        tier, weight, gain = 'Pilot',0,None
        if checkpoint:
            # Compare fixed candidate vs baseline on the same games (Brier loss).
            gain = sum((p-y)**2-(max(.05,min(.95,p+d))-y)**2 for _,(p,d),y in window)/len(window)
            tier, weight = ('High',3) if gain >= .005 else ('Medium',2) if gain >= .002 else ('Low',1) if gain >= .0005 else ('Not qualified',0)
        output[key] = dict(games=n,checkpoint=checkpoint,tier=tier,weight=weight,brier_gain=round(gain,6) if gain is not None else None)
    if output['matchup_advantage']['games'] == 0:
        output['matchup_advantage']['tier'] = 'Awaiting data'
    return output

def capture(pool):
    data = json.loads(ARCHIVE.read_text()) if ARCHIVE.exists() else {'version': 1, 'games': {}, 'completed': {}}
    games, completed = data['games'], data['completed']
    quotes = json.loads(Path('lines.json').read_text()) if Path('lines.json').exists() else {}
    now = dt.datetime.now(dt.timezone.utc)
    today = now.astimezone(ZoneInfo('America/Detroit')).date()
    pending = {dt.date.fromisoformat(g['slate']) for g in games.values() if g.get('result') is None and not g.get('closed')}
    dates = pending | {today + dt.timedelta(days=n) for n in (-1, 0, 1)}
    for day in sorted(dates):
        try:
            rows = fetch('games', sport='Basketball', level='pro', date=day.isoformat())['games']
        except (OSError, ValueError, KeyError) as error:
            print(f'NBA scoreboard {day}: {error}')
            continue
        for game in rows:
            observed = dt.datetime.now(dt.timezone.utc)
            key = str(game['id'])
            away, home = str(game['away']['id']), str(game['home']['id'])
            tip = instant(game['date'])
            if game['status'].lower().startswith('final'):
                try:
                    a, h = map(int, game['score'].split(' – '))
                except ValueError:
                    continue
                if a == h:
                    continue
                finished = completed.setdefault(key, dict(tip=game['date'], result_at=observed.isoformat(),
                                                          teams=[away, home], scores=[a, h]))
                if key in games:
                    games[key].update(result=int(h > a), result_at=finished['result_at'])
            elif game['status'].lower() in ('canceled', 'cancelled', 'postponed'):
                if key in games:
                    games[key]['closed'] = game['status']
            elif game.get('state') == 'pre' and observed < tip:
                try:
                    report_rows = fetch('nba/injuries', away=away, home=home).get('teams', [])
                except (OSError, ValueError):
                    report_rows = []
                observed = dt.datetime.now(dt.timezone.utc)
                if observed >= tip:
                    continue
                injuries = {str(row['id']): row for row in report_rows}
                valid = [q for q in quotes.get('basketball/nba/'+key, [])
                         if instant(q['at']) <= observed and moneyline(q.get('away')) and moneyline(q.get('home'))]
                odds = max(valid, key=lambda q: q['at'], default={})
                row = snapshot(game, injuries, completed, odds, observed, pool)
                if dt.datetime.now(dt.timezone.utc) >= tip:
                    continue
                entry = games.setdefault(key, {'slate': day.isoformat(), 'tip': game['date']})
                entry.pop('closed', None)
                entry['tip'] = game['date']
                training = sorted(
                    ((prior['latest'], prior['result']) for prior in games.values()
                     if prior.get('result') is not None and 'latest' in prior
                     and instant(prior['result_at']) < observed),
                    key=lambda sample: sample[0]['at'])[-600:]
                if len(training) >= MIN_TRAIN:
                    row['shadow_probability'] = estimate(fit(training, FEATURES), vector(row, FEATURES))
                    rows_with_odds = [(sample, result) for sample, result in training
                                      if sample['features'].get('market') is not None]
                    if row['features'].get('market') is not None and len(rows_with_odds) >= MIN_TRAIN:
                        fields = (*FEATURES, 'market')
                        row['shadow_with_market'] = estimate(fit(rows_with_odds, fields), vector(row, fields))
                entry.setdefault('initial', row)
                entry['latest'] = row
                if len(entry.get('refined', {})) < 3:
                    refined = refined_snapshot(game, injuries, completed, row, pool)
                    captured = dt.datetime.now(dt.timezone.utc)
                    if captured < tip and row['baseline'] is not None:
                        for metric,value in refined.items():
                            if value is not None and math.isfinite(value):
                                entry.setdefault('refined', {}).setdefault(metric,dict(value=value,baseline=row['baseline'],at=captured.isoformat()))
                if 'rim_size' not in entry:
                    rim = rim_size_snapshot(away=game['away'], home=game['home'],
                                            injuries=injuries, baseline=row['baseline'], pool=pool)
                    captured = dt.datetime.now(dt.timezone.utc)
                    if rim and captured < tip:
                        entry['rim_size'] = dict(rim, at=captured.isoformat())
                if len(entry.get('quality', {})) < len(QUALITY_FIELDS):
                    quality = quality_snapshot(game['away'], game['home'], row['baseline'], observed, pool)
                    captured = dt.datetime.now(dt.timezone.utc)
                    if captured < tip:
                        for metric, sample in quality.items():
                            entry.setdefault('quality', {}).setdefault(metric, dict(sample, at=captured.isoformat()))
                # Keep the original pilot measurements frozen for qualification. Refresh a separate
                # active injury/height snapshot when the reported absences change or it ages out.
                signature = json.dumps([
                    (str(team_id), bool(report.get('available')), sorted(
                        (str(player.get('athleteId') or ''), player_name(player.get('name') or ''))
                        for player in report.get('players', []) if player.get('out')))
                    for team_id, report in sorted(injuries.items())
                ], separators=(',', ':'))
                active = entry.get('weighted_latest', {})
                active_at = active.get('at')
                refresh = (active.get('signature') != signature or not active_at or
                           (observed-instant(active_at)).total_seconds() >= 12*3600)
                if refresh and row['baseline'] is not None:
                    absence = list(pool.map(lambda team: refined_absence(team, injuries.get(str(team['id']))),
                                            (game['away'], game['home'])))
                    impact = difference(*absence)
                    size = rim_size_snapshot(away=game['away'], home=game['home'],
                                             injuries=injuries, baseline=row['baseline'], pool=pool)
                    measured = dt.datetime.now(dt.timezone.utc)
                    if measured < tip:
                        stamp = measured.isoformat()
                        entry['weighted_latest'] = dict(
                            at=stamp, signature=signature,
                            injury_impact_v2=dict(value=impact, baseline=row['baseline'], at=stamp)
                            if impact is not None and math.isfinite(impact) else None,
                            rim_size=dict(size, at=stamp) if size is not None else None)
    data['adaptive_policy'] = adaptive_policy(games)
    data['quality_evaluation'] = quality_report(games)
    data['evaluation'] = {phase: report(games, phase) for phase in ('initial', 'latest')}
    data['min_training_games'] = MIN_TRAIN
    data['rim_size_evaluation'] = rim_size_report(games)
    ARCHIVE.write_text(json.dumps(data, sort_keys=True, separators=(',', ':'))+'\n')
    print('NBA pilot:', len(games), 'captured games;', data['evaluation'])


if __name__ == '__main__':
    with ThreadPoolExecutor(max_workers=2) as pool:
        capture(pool)
