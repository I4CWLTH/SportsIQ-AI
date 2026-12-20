"""Forward-only NCAA men's basketball shadow experiment. Never writes predictions.json."""
from __future__ import annotations
import datetime as dt
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import json
import math
from pathlib import Path
import re
import urllib.request
from zoneinfo import ZoneInfo

from predictions import fetch, instant

ARCHIVE = Path("college-pilot.json")
OFFICIAL = Path("predictions.json")
VERSION = "college-weighted-shadow-v1"
START_DATE = "2026-12-21"
TARGET = 100
BATCH = 8
PROVIDER = "https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball/"
API = "mens-college-basketball"
UTC = dt.timezone.utc
SAFE_ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, ArithmeticError)
SOURCES = {
    "season_record": "Season record (unchanged baseline)",
    "home_court": "Home / away, neutral court (unchanged baseline)",
    "injury": "Reported out players' production (incomplete reporting possible)",
    "recent_form": "Last five completed games, weighted scoring margins",
    "fatigue": "Rest, 72-hour congestion, designated-away games",
    "market": "Named sportsbook, matched two-sided pregame moneyline",
    "rim_size": "Listed forwards/centers height; roster proxy, not playing-time estimate",
    "matchup": "Recent paint, perimeter and rebounding profile vs opponent",
    "net_rating": "Recent score differential per estimated 100 possessions",
    "schedule_strength": "Recent opponent win rate before snapshot",
    "shooting_efficiency": "Recent effective field-goal percentage",
    "historical_learning": "Chronological college Elo fitted on available completed schedules",
}
# Independent, provisional college coefficients; not the NBA policy.
# Values are percentage-probability adjustments per metric unit, capped individually.
POLICY = {
    "injury": ("High", .003, .045, "injury"),
    "recent_form": ("Medium", .0015, .025, "performance"),
    "fatigue": ("Medium", .022, .028, "fatigue"),
    "market": ("Low", .065, .018, "context"),
    "rim_size": ("Medium", .010, .030, "interior"),
    "matchup": ("Low", .002, .020, "interior"),
    "net_rating": ("High", .0024, .045, "performance"),
    "schedule_strength": ("High", .10, .040, "context"),
    "shooting_efficiency": ("Medium", .13, .025, "performance"),
    "historical_learning": ("Low", .08, .025, "context"),
}
GROUP_LIMITS = {"injury":.045,"fatigue":.028,"interior":.036,"performance":.055,"context":.05}
CAP = .12

def clock():
    return dt.datetime.now(UTC)

def numeric(value):
    return isinstance(value,(float,int)) and not isinstance(value,bool) and math.isfinite(value)

def clip(x, lo, hi):
    return max(lo, min(hi,x))

def parse_number(value):
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (ValueError,TypeError):
        return None

def average(values):
    return sum(values)/len(values) if values else None

def diff(home, away):
    return home-away if numeric(home) and numeric(away) else None

def safe(fn, *args):
    try:
        return fn(*args)
    except SAFE_ERRORS:
        return None

@lru_cache(maxsize=1600)
def espn(path):
    req = urllib.request.Request(PROVIDER+path, headers={"User-Agent":"SportsIQ-AI/1.0","Accept":"application/json"})
    with urllib.request.urlopen(req, timeout=7) as response:
        return json.load(response)

@lru_cache(maxsize=1000)
def schedule(team, season):
    return espn(f"teams/{team}/schedule?season={season}")["events"]

def past(team, season, cutoff):
    """Only completed games sufficiently before the snapshot; exclude future/current games."""
    events = safe(schedule, team, season)
    if not isinstance(events,list):
        return []
    result = []
    for event in events:
        try:
            comp=event["competitions"][0]
            tip=instant(comp.get("date") or event["date"])
            state=comp["status"]["type"]
            if not state.get("completed") or state.get("state")!="post" or not str(state.get("description","")).lower().startswith("final") or tip >= cutoff-dt.timedelta(hours=4):
                continue
            sides=comp["competitors"]
            if len(sides)!=2:
                continue
            ids=[str(s["team"]["id"]) for s in sides]
            if team not in ids or ids[0]==ids[1]:
                continue
            scores=[parse_number(s["score"].get("value") if isinstance(s["score"],dict) else s["score"]) for s in sides]
            if any(v is None for v in scores) or scores[0]==scores[1]:
                continue
            i=ids.index(team)
            home=next((str(s["team"]["id"]) for s in sides if s.get("homeAway")=="home"),None)
            result.append(dict(tip=tip,id=str(event["id"]),team=team,opponent=ids[1-i],
                won=scores[i]>scores[1-i],margin=scores[i]-scores[1-i],home=home,
                neutral=comp.get("neutralSite") is True,away=sides[i].get("homeAway")=="away" and comp.get("neutralSite") is not True))
        except SAFE_ERRORS:
            continue
    return sorted(result,key=lambda g:g["tip"],reverse=True)

@lru_cache(maxsize=1000)
def box(event):
    data=espn("summary?event="+event)
    result={}
    for row in data["boxscore"]["teams"]:
        value={s["name"]:s["displayValue"] for s in row["statistics"]}
        def pair(name):
            a,b=value[name].split("-")
            return float(a),float(b)
        fgm,fga=pair("fieldGoalsMade-fieldGoalsAttempted")
        threes,_=pair("threePointFieldGoalsMade-threePointFieldGoalsAttempted")
        ftm,fta=pair("freeThrowsMade-freeThrowsAttempted")
        orb=float(value["offensiveRebounds"])
        tov=float(value.get("totalTurnovers",value.get("turnovers")))
        poss=fga+.44*fta-orb+tov
        if poss<=0 or fga<=0 or any(not numeric(x) or x<0 for x in (fgm,fga,threes,ftm,fta,orb,tov)):
            continue
        paint=parse_number(value.get("pointsInPaint"))
        drb=parse_number(value.get("defensiveRebounds"))
        result[str(row["team"]["id"])]=dict(points=2*fgm+threes+ftm,poss=poss,fgm=fgm,fga=fga,threes=threes,orb=orb,paint=paint,drb=drb)
    return result

def quality(history, team):
    samples=[]; profiles=[]
    for g in history[:5]:
        b=safe(box,g["id"])
        if not b or team not in b or g["opponent"] not in b:
            continue
        a,h=b[team],b[g["opponent"]]
        poss=(a["poss"]+h["poss"])/2
        samples.append((a["points"]-h["points"],poss,a["fgm"],a["threes"],a["fga"]))
        if all(numeric(x) for x in (a["paint"],h["paint"],a["drb"],h["drb"])) and a["orb"]+h["drb"]>0 and h["orb"]+a["drb"]>0:
            profiles.append((100*a["paint"]/poss,300*a["threes"]/poss,100*a["orb"]/(a["orb"]+h["drb"]),
                             100*h["paint"]/poss,300*h["threes"]/poss,100*h["orb"]/(h["orb"]+a["drb"])))
    result={}
    if len(samples)>=3:
        total=[sum(r[i] for r in samples) for i in range(5)]
        result["net_rating"]=100*total[0]/total[1]
        result["shooting_efficiency"]=(total[2]+.5*total[3])/total[4]
    if len(profiles)>=3:
        result["profile"]=[average([p[i] for p in profiles]) for i in range(6)]
    return result

def recent_form(history):
    if len(history)<3:
        return None
    rows=history[:5]
    w=[.82**i for i in range(len(rows))]
    return sum(g["margin"]*x for g,x in zip(rows,w))/sum(w)

def rest(history, tip):
    if not history:
        return None
    hours=(tip-history[0]["tip"]).total_seconds()/3600
    if hours<0:return None
    congestion=sum(0<=(tip-g["tip"]).total_seconds()<=72*3600 for g in history)
    road=sum(g["away"] and 0<=(tip-g["tip"]).total_seconds()<=7*24*3600 for g in history)
    return min(hours/24,4)/4-.15*int(hours<30)-.10*max(0,congestion-1)-.07*road

def strength(history, team, season, cutoff):
    rates=[]; extra=[]
    for opponent in dict.fromkeys(g["opponent"] for g in history[:5]):
        rows=[r for r in past(opponent,season,cutoff) if r["opponent"]!=team]
        if len(rows)>=3:
            rates.append((sum(r["won"] for r in rows)+2)/(len(rows)+4))
            extra.extend(rows)
    return (average(rates) if len(rates)>=3 else None),extra

@lru_cache(maxsize=1000)
def roster(team):
    return fetch(API+"/roster",team=team)["players"]

@lru_cache(maxsize=1000)
def player_stats(player):
    return {r["label"]:parse_number(r["value"]) for r in fetch(API+"/player-stats",player=player)["stats"]}

def roster_height(team, report):
    rows=safe(roster,team)
    if not isinstance(rows,list):return None
    outs={str(p.get("athleteId")) for p in (report or {}).get("players",[]) if p.get("out")}
    heights=[]
    for p in rows:
        height=p.get("heightInches")
        pos=str(p.get("position","")).upper()
        if str(p.get("id")) not in outs and any(t in pos for t in ("F","C")) and numeric(height) and 65<=height<=95:
            heights.append(height)
    return average(heights) if len(heights)>=3 else None

def absence(report):
    if not isinstance(report,dict) or report.get("available") is not True:
        return None
    outs=[p for p in report.get("players",[]) if p.get("out")]
    # An empty listing means zero *reported* production loss, never proof everyone is healthy.
    if not outs:return 0.
    total=0.
    for p in outs:
        pid=str(p.get("athleteId") or "")
        if not pid.isdigit():return None
        stats=safe(player_stats,pid)
        if not stats or not numeric(stats.get("GP")) or stats["GP"]<=0:
            return None
        pts,minutes,reb,ast=[stats.get(k) for k in ("PTS","MIN","REB","AST")]
        if not all(numeric(x) and x>=0 for x in (pts,minutes,reb,ast)) or minutes>40:
            return None
        # Production above a reserve floor. Big-minute stars contribute disproportionately.
        total+=max(0.,pts+.6*reb+.6*ast-4.)*min(minutes/25,1.25)
    return total

def moneyline(v):
    if isinstance(v,str):
        v=v.strip().replace("−","-")
        if v.lower() in ("even","evens"):v="100"
        if not re.fullmatch(r"[+-]?\d+",v):return None
        v=int(v)
    if not isinstance(v,int) or isinstance(v,bool) or not 100<=abs(v)<=100000:return None
    return 100/(v+100) if v>0 else -v/(100-v)

def market_quote(game, deadline):
    data=safe(espn,"summary?event="+str(game["id"]))
    if not data or clock()>=deadline:return None
    try:
        c=data["header"]["competitions"][0]
        if str(data["header"]["id"])!=str(game["id"]) or c["status"]["type"]["state"]!="pre":return None
        ids={x["homeAway"]:str(x["team"]["id"]) for x in c["competitors"]}
        if ids!={s:str(game[s]["id"]) for s in ("home","away")}:return None
    except SAFE_ERRORS:return None
    for q in data.get("pickcenter",[]):
        book=q.get("provider",{}).get("name")
        h=moneyline(q.get("homeTeamOdds",{}).get("moneyLine"))
        a=moneyline(q.get("awayTeamOdds",{}).get("moneyLine"))
        if h is None or a is None:
            h=moneyline(q.get("moneyline",{}).get("home",{}).get("close",{}).get("odds"))
            a=moneyline(q.get("moneyline",{}).get("away",{}).get("close",{}).get("odds"))
        if isinstance(book,str) and book.strip() and h and a:
            return dict(probability=h/(h+a),book=book.strip())
    return None

def elo_probability(rows, home, away, neutral):
    # Fixed K-factor college historical model, fit chronologically only on completed prior games.
    unique={}
    for g in rows:
        unique.setdefault(g["id"],g)
    if sum(home in (r["team"],r["opponent"]) for r in unique.values())<5 or sum(away in (r["team"],r["opponent"]) for r in unique.values())<5:
        return None
    ratings={}
    def probability(a,b,bonus=0):
        return 1/(1+10**((clip(b-a-bonus,-1000,1000))/400))
    for g in sorted(unique.values(),key=lambda g:(g["tip"],g["id"])):
        a,b=g["team"],g["opponent"]
        ar,br=ratings.get(a,1500.),ratings.get(b,1500.)
        bonus=0 if g["neutral"] or not g["home"] else 35 if g["home"]==a else -35
        change=20*(int(g["won"])-probability(ar,br,bonus))
        ratings[a],ratings[b]=ar+change,br-change
    return probability(ratings.get(home,1500.),ratings.get(away,1500.),0 if neutral else 35)

def matchup(h,a):
    if h is None or a is None:return None
    return average([(h[i]+a[i+3]-a[i]-h[i+3])/2 for i in range(3)])

def score(base, factors, measured):
    if not numeric(base) or not 0<=base<=1:raise ValueError("invalid baseline")
    signals={}
    for key,field in (("season_record","recordEdge"),("home_court","homeEdge")):
        value=factors.get(field)
        signals[key]=dict(tier="Baseline",available=numeric(value),delta=value if numeric(value) else None,source=SOURCES[key])
    for key,(tier,scale,max_delta,group) in POLICY.items():
        v=measured.get(key)
        v=v if numeric(v) else None
        signals[key]=dict(tier=tier,available=v is not None,value=v,delta=clip(v*scale,-max_delta,max_delta) if v is not None else None,source=SOURCES[key],group=group)
    for group,cap in GROUP_LIMITS.items():
        members=[v for v in signals.values() if v.get("group")==group and v["available"]]
        exposure=sum(abs(v["delta"]) for v in members)
        if exposure>cap:
            for v in members:v["delta"]*=cap/exposure
    change=sum(v["delta"] for k,v in signals.items() if k in POLICY and v["available"])
    final=clip(base+clip(change,-CAP,CAP),.05,.95)
    if change:
        for key in POLICY:
            if signals[key]["available"]:signals[key]["delta"]*=(final-base)/change
    for v in signals.values():
        if numeric(v["delta"]):v["delta"]=round(v["delta"],7)
    return final,signals

def snapshot(game, observed):
    tip=instant(game["date"])
    cutoff=observed
    base=game["probability"]
    if game.get("state")!="pre" or not numeric(base) or not isinstance(game.get("factors"),dict) or tip<=clock() or cutoff>=tip:
        return None
    h,a=str(game["home"]["id"]),str(game["away"]["id"])
    season=tip.year+int(tip.month>=7)
    ah,hh=past(a,season,cutoff),past(h,season,cutoff)
    if clock()>=tip:return None
    aq,hq=quality(ah,a),quality(hh,h)
    if clock()>=tip:return None
    aso,ae=strength(ah,a,season,cutoff)
    hso,he=strength(hh,h,season,cutoff)
    report=None
    try: report=fetch(API+"/injuries",away=a,home=h)
    except SAFE_ERRORS:pass
    reports={str(r.get("id")):r for r in (report or {}).get("teams",[])}
    abs_a,abs_h=absence(reports.get(a)),absence(reports.get(h))
    height_a,height_h=roster_height(a,reports.get(a)),roster_height(h,reports.get(h))
    quote=market_quote(game,tip)
    learned=elo_probability(ah+hh+ae+he,h,a,game.get("neutralSite") is True)
    measured=dict(injury=diff(abs_a,abs_h),recent_form=diff(recent_form(hh),recent_form(ah)),
        fatigue=diff(rest(hh,tip),rest(ah,tip)),market=diff(quote["probability"] if quote else None,base),
        rim_size=diff(height_h,height_a),matchup=matchup(hq.get("profile"),aq.get("profile")),
        net_rating=diff(hq.get("net_rating"),aq.get("net_rating")),
        schedule_strength=diff(hso,aso),shooting_efficiency=diff(hq.get("shooting_efficiency"),aq.get("shooting_efficiency")),
        historical_learning=diff(learned,base))
    captured=clock()
    if captured>=tip:return None
    final,signals=score(base,game["factors"],measured)
    # A non-evaluable snapshot is retried while still safely pregame, not counted as a successful model observation.
    if sum(signals[k]["available"] for k in POLICY)<3:
        return None
    return dict(version=VERSION,tip=game["date"],date=tip.astimezone(ZoneInfo("America/Detroit")).date().isoformat(),
        baselineObservedAt=cutoff.isoformat(),capturedAt=captured.isoformat(),teams={"home":game["home"]["name"],"away":game["away"]["name"]},
        teamIds={"home":h,"away":a},baselineProbability=base,enhancedProbability=final,
        baselineSide="home" if base>=.5 else "away",enhancedSide="home" if final>=.5 else "away",
        signals=signals,quote=quote,completed=None)

def grade(archive, official):
    slates={}
    for key,row in archive["games"].items():
        if row["completed"] is not None or clock()<instant(row["tip"]):continue
        p=official.get("Basketball/college/"+key)
        result=p.get("result") if isinstance(p,dict) and p.get("side") in ("home","away") else None
        if result in ("Yes","No"):
            win=p["side"] if result=="Yes" else ("away" if p["side"]=="home" else "home")
            row["completed"]={"winner":win,"gradedAt":clock().isoformat(),"source":"Official SportsIQ graded archive"}
        elif result in ("Canceled","Draw"):
            row["completed"]={"winner":None,"gradedAt":clock().isoformat(),"status":result}
        else:
            day=row["date"]
            if day not in slates:
                try:
                    data=fetch("games",sport="Basketball",level="college",date=day)
                    slates[day]={str(g["id"]):g for g in data["games"]}
                except SAFE_ERRORS:slates[day]={}
            game=slates[day].get(key)
            if not game or any(str(game[s]["id"])!=row["teamIds"][s] for s in ("home","away")):continue
            status=str(game.get("status","")).lower()
            if status.startswith("final") and game.get("state")=="post":
                try: away,home=map(int,game["score"].split(" – "))
                except SAFE_ERRORS:continue
                if home!=away:row["completed"]={"winner":"home" if home>away else "away","gradedAt":clock().isoformat(),"source":"SportsIQ verified final score"}
                else:row["completed"]={"winner":None,"gradedAt":clock().isoformat(),"status":"Draw"}
            elif status in ("canceled","cancelled"):
                row["completed"]={"winner":None,"gradedAt":clock().isoformat(),"status":"Canceled"}

def report(archive):
    rows=sorted(archive["games"].values(),key=lambda v:(v["tip"],v["teamIds"]["home"],v["teamIds"]["away"]))
    valid=[r for r in rows if r.get("completed") and r["completed"].get("winner") in ("home","away")][:TARGET]
    pending=sum(r.get("completed") is None for r in rows)
    unavailable=sum(bool(r.get("completed")) and r["completed"].get("winner") is None for r in rows)
    n=len(valid); bc=ec=flips=helped=harmed=0; bl=el=0.
    coverage={k:0 for k in SOURCES}
    for r in valid:
        w=r["completed"]["winner"]; y=float(w=="home")
        b=r["baselineSide"]==w;e=r["enhancedSide"]==w
        bc+=b;ec+=e;flips+=r["baselineSide"]!=r["enhancedSide"];helped+=e and not b;harmed+=b and not e
        bl+=(r["baselineProbability"]-y)**2;el+=(r["enhancedProbability"]-y)**2
        for k in coverage:coverage[k]+=bool(r["signals"][k]["available"])
    return dict(target=TARGET,saved=len(rows),graded=n,pending=pending,excluded=unavailable,baselineCorrect=bc,enhancedCorrect=ec,
        baselineAccuracy=bc/n if n else None,enhancedAccuracy=ec/n if n else None,baselineBrier=bl/n if n else None,
        enhancedBrier=el/n if n else None,flipped=flips,helped=helped,harmed=harmed,coverage=coverage,complete=n>=TARGET)

def write_archive(archive):
    archive["evaluation"]=report(archive)
    tmp=ARCHIVE.with_suffix(".tmp")
    tmp.write_text(json.dumps(archive,indent=2,sort_keys=True,allow_nan=False)+"\n")
    tmp.replace(ARCHIVE)

def run():
    archive=json.loads(ARCHIVE.read_text()) if ARCHIVE.exists() else dict(version=VERSION,startDate=START_DATE,games={})
    if archive["version"]!=VERSION or archive["startDate"]!=START_DATE:raise ValueError("incompatible archive")
    official=json.loads(OFFICIAL.read_text())
    grade(archive,official)
    write_archive(archive)
    progress=report(archive)
    needed=TARGET-progress["graded"]-progress["pending"]
    if needed<=0:return
    today=clock().astimezone(ZoneInfo("America/Detroit")).date()
    candidates=[]
    for day in (today,today+dt.timedelta(days=1)):
        if day.isoformat()<START_DATE:continue
        try:
            data=fetch("games",sport="Basketball",level="college",date=day.isoformat())
            observed=instant(data["fetchedAt"])
            if not 0<=(clock()-observed).total_seconds()<=180:continue
            for g in data["games"]:
                if str(g["id"]) in archive["games"] or g.get("state")!="pre" or not numeric(g.get("probability")) or not g.get("factors"):
                    continue
                if instant(g["date"])>clock()+dt.timedelta(minutes=5):
                    candidates.append((g,observed))
        except SAFE_ERRORS as exc:
            print(f"College slate unavailable: {day}: {type(exc).__name__}")
    # Most imminent games first, deduplicate event ids and keep the first cohort fixed.
    dedup={str(g["id"]):(g,obs) for g,obs in sorted(candidates,key=lambda x:x[0]["date"],reverse=True)}
    jobs=sorted(dedup.values(),key=lambda x:(x[0]["date"],str(x[0]["id"])))[:min(BATCH,needed)]
    def capture(job):
        try:return str(job[0]["id"]),snapshot(*job)
        except SAFE_ERRORS as exc:
            print(f"College snapshot unavailable {job[0].get('id')}: {type(exc).__name__}")
            return str(job[0]["id"]),None
    with ThreadPoolExecutor(max_workers=4) as pool:
        for key,row in pool.map(capture,jobs):
            if row is not None and key not in archive["games"]:
                archive["games"][key]=row
                write_archive(archive)
    print(json.dumps(report(archive),sort_keys=True))

if __name__=="__main__":
    run()
