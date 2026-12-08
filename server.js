import {practiceAccounts, startNbaPracticeAutoPicks} from './practice-accounts.js';
import http from 'node:http';
import {readFileSync} from 'node:fs';
const sports=['Basketball','Football','Baseball','Soccer','Hockey','Cricket'];
const config={Basketball:['basketball','nba'],Football:['football','nfl'],Baseball:['baseball','mlb'],Soccer:['soccer','eng.1'],Hockey:['hockey','nhl']};
const collegeConfig = {
  Basketball: ['basketball', 'mens-college-basketball', 'groups=50'],
  Football: ['football', 'college-football', 'groups=80'],
  Baseball: ['baseball', 'college-baseball'],
  Soccer: ['soccer', 'usa.ncaa.m.1'],
  Hockey: ['hockey', 'mens-college-hockey'],
};
const html=readFileSync(new URL('./index.html',import.meta.url),'utf8');
const cache=new Map();
const arenaPhotos=new Map(['basketball','football','baseball','soccer','hockey'].map(sport=>[
  '/arena-photos/'+sport+'.webp',readFileSync(new URL('./arena-photos/'+sport+'.webp',import.meta.url)),
]));
function record(t){const text=t?.records?.find(x=>x.type==='total')?.summary||t?.records?.[0]?.summary||'';const m=text.match(/^(\d+)-(\d+)/);return {text,w:m?+m[1]:null,l:m?+m[2]:null}}
function recordFactors(a,h,minGames=5,homeEdge=.025){
  if(a.w===null||h.w===null||a.w+a.l<minGames||h.w+h.l<minGames)return null;
  const away=(a.w+2)/(a.w+a.l+4),home=(h.w+2)/(h.w+h.l+4);
  if(!homeEdge&&home===away)return null;
  return {away,home,recordEdge:(home-away)*.65,homeEdge};
}
function seasonNotice(league,slug,date,hasGames){
  if(hasGames)return null;
  const calendarStart=league?.calendarStartDate?.slice(0,10);
  const calendarEnd=league?.calendarEndDate?.slice(0,10);
  const knownEnd=calendarEnd||league?.season?.endDate?.slice(0,10);
  if(slug==='mlb'&&knownEnd?.startsWith('2026-')&&date>='2027-02-19')return null;
  if(!(knownEnd&&date>knownEnd)&&!(calendarStart&&date<calendarStart))return null;
  const notice={label:league?.name||slug};
  // Official 2027 dates apply only between the prior season and spring play.
  if(slug==='mlb'&&date>knownEnd&&date<'2027-02-19'&&knownEnd?.startsWith('2026-')){
    notice.nextStart='2027-03-24';
    notice.nextLabel='Regular season starts';
    notice.springStart='2027-02-19';
    notice.source='https://www.mlb.com/press-release/press-release-mlb-announces-2027-spring-training-schedule';
  }
  return notice;
}
const impactLeaderStats=new Set([
  'pointsPerGame','reboundsPerGame','assistsPerGame','passingLeader','rushingLeader','receivingLeader',
  'homeRuns','battingAverage','runsBattedIn','earnedRunAverage','strikeouts',
]);
function playerLeaders(competitor){
  return (competitor.leaders||[]).filter(stat=>impactLeaderStats.has(stat.name)).flatMap(stat=>
    (stat.leaders||[]).filter(leader=>leader.athlete?.displayName&&leader.displayValue).map(leader=>({
      id:String(leader.athlete.id||''),name:leader.athlete.displayName,
      category:stat.displayName,value:leader.displayValue,
    })));
}
// Apply only qualified signals with actual pregame snapshots. Keep a separate baseline for grading.
function adaptivePick(game, archive){
  if(game.state!=='pre'||!Number.isFinite(game.probability))return;
  const entry=archive?.games?.[game.id], policy=archive?.adaptive_policy;
  if(!policy)return;
  const base=game.probability;
  game.baselineProbability=base;
  const initial=entry?.initial, f=initial?.features??{}, samples=entry?.quality??{};
  const finite=Number.isFinite;
  const cutoffTime=Math.min(Date.now(),Date.parse(game.date));
  const pregame=sample=>sample?.at&&Date.parse(sample.at)<cutoffTime;
  const marketRow=finite(f.market)&&pregame(initial)?initial:entry?.latest;
  const market=marketRow?.features?.market;
  const values={
    availability:finite(f.availability)?.05*f.availability:null,
    form_rest:finite(f.form)&&finite(f.rest)?.04*f.form+.02*f.rest:null,
    market:pregame(marketRow)&&finite(market)&&finite(marketRow?.baseline)?.25*(.5+market-marketRow.baseline):null,
    rim_size:pregame(entry?.rim_size)?entry.rim_size.with_size-entry.rim_size.baseline:null,
    ...Object.fromEntries(Object.entries(samples).filter(([,row])=>pregame(row)).map(([key,row])=>[key,row.adjusted-row.baseline]))
  };
  // Refined pilots use frozen, pre-tip snapshots and their own qualification history.
  for(const [key,scale] of [['injury_impact_v2',.05],['recent_form_v2',.04],['fatigue_v2',.02]]){
    const sample=entry?.refined?.[key];
    values[key]=finite(sample?.value)&&Date.parse(sample.at)<Math.min(Date.now(),Date.parse(game.date))
      ?scale*sample.value:null;
  }
  const evidence={};
  let sum=0,weightSum=0;
  for(const [key,row] of Object.entries(policy)){
    const delta=values[key], weight=!['availability','form_rest'].includes(key)&&[1,2,3].includes(row.weight)?row.weight:0;
    const used=weight>0&&finite(delta);
    if(used){sum+=weight*Math.max(-.05,Math.min(.05,delta));weightSum+=weight;}
    evidence[key]={...row,used,delta:used?delta:null};
  }
  // Limit combined correction to avoid correlated signals amplifying one another.
  const correction=weightSum?Math.max(-.08,Math.min(.08,sum/Math.max(3,weightSum/2))):0;
  // Evaluate the fixed 10% shadow blend against frozen pregame baselines.
  // Only completed games known before this prediction may qualify the blend.
  const now=Date.now(), tip=Date.parse(game.date);
  const cutoff=Math.min(now,tip);
  const graded=Object.values(archive.games??{}).filter(g=>{
    const r=g.latest;
    return (g.result===0||g.result===1)&&finite(r?.baseline)&&finite(r?.shadow_probability)
      &&r.shadow_probability>=0&&r.shadow_probability<=1
      &&Date.parse(r.at)<Date.parse(g.tip)&&Date.parse(g.result_at)<cutoff;
  }).sort((a,b)=>Date.parse(a.result_at)-Date.parse(b.result_at)).slice(-100);
  let baseLoss=0,blendLoss=0,baseCorrect=0,blendCorrect=0;
  for(const g of graded){
    const b=g.latest.baseline,p=.9*b+.1*g.latest.shadow_probability,y=g.result;
    baseLoss+=(b-y)**2;blendLoss+=(p-y)**2;
    baseCorrect+=Number(Number(b>=.5)===y);blendCorrect+=Number(Number(p>=.5)===y);
  }
  const eligible=graded.length>=25&&blendLoss<baseLoss&&blendCorrect>=baseCorrect;
  const latest=entry?.latest, observed=Date.parse(latest?.at);
  const sameTeams=String(latest?.teams?.[0]?.id)===String(game.away.id)
    &&String(latest?.teams?.[1]?.id)===String(game.home.id);
  const usable=eligible&&sameTeams&&finite(latest?.shadow_probability)
    &&latest.shadow_probability>=0&&latest.shadow_probability<=1
    &&observed<cutoff&&now-observed<=24*60*60*1000;
  const aiCorrection=usable?.1*(latest.shadow_probability-base):0;
  game.probability=Math.max(.05,Math.min(.95,base+Math.max(-.08,Math.min(.08,correction+aiCorrection))));
  game.adaptive={signals:evidence,correction:game.probability-base,baseline:base,
    shadow:{used:usable,weight:usable?.1:0,probability:usable?latest.shadow_probability:null,
      correction:aiCorrection,validationGames:graded.length,eligible,
      baselineBrier:graded.length?baseLoss/graded.length:null,
      blendBrier:graded.length?blendLoss/graded.length:null}};
}
async function games(sport,date,level){const feeds=level==='college'?collegeConfig:config;if(!Object.hasOwn(feeds,sport))return {games:[],available:false,message:sport==='Cricket'?'Cricket feed not configured; no fixtures will be invented.':'Unsupported sport'};if(!/^\d{4}-\d{2}-\d{2}$/.test(date))throw Error('Invalid date');const key=level+sport+date;if(cache.has(key)&&Date.now()-cache.get(key).time<120000)return cache.get(key).value;const [kind,league,filter]=feeds[sport],ds=date.replaceAll('-','');const url='https://site.api.espn.com/apis/site/v2/sports/'+kind+'/'+league+'/scoreboard?dates='+ds+'&limit=100'+(filter?'&'+filter:'');const controller=new AbortController();const timeout=setTimeout(()=>controller.abort(),10000);let data;try{const res=await fetch(url,{signal:controller.signal,headers:{'user-agent':'SportsIQ-AI/1.0','accept':'application/json'}});if(!res.ok)throw Error('Provider returned '+res.status);data=await res.json()}finally{clearTimeout(timeout)}const mapped=(data.events||[]).map(e=>{const c=e.competitions?.[0]||{},home=c.competitors?.find(t=>t.homeAway==='home'),away=c.competitors?.find(t=>t.homeAway==='away');if(!home||!away)return null;const hr=record(home),ar=record(away),pre=e.status?.type?.state==='pre',factors=pre?(level==='college'&&sport==='Basketball'?recordFactors(ar,hr,1,c.neutralSite?0:.025):recordFactors(ar,hr)):null;return{id:e.id,date:e.date,neutralSite:c.neutralSite??null,state:e.status?.type?.state,status:e.status?.type?.description||'Scheduled',league:data.leagues?.[0]?.name||league,venue:c.venue?.fullName||'',home:{id:home.team?.id,name:home.team?.displayName||'Home',record:hr.text,leaders:pre?playerLeaders(home):[],color:home.team?.color||'',logo:home.team?.logo||''},away:{id:away.team?.id,name:away.team?.displayName||'Away',record:ar.text,leaders:pre?playerLeaders(away):[],color:away.team?.color||'',logo:away.team?.logo||''},factors,probability:factors?Math.max(.05,Math.min(.95,.5+factors.recordEdge+factors.homeEdge)):null,score:e.status?.type?.state==='pre'?'':away.score+' – '+home.score,source:e.links?.[0]?.href||'https://www.espn.com/'}}).filter(Boolean);if(sport==='Basketball'&&level==='pro'){try{const archive=await rimPilotArchive();for(const game of mapped)adaptivePick(game,archive)}catch{}}const value={games:mapped,seasonNotice:seasonNotice(data.leagues?.[0],league,date,mapped.length>0),available:true,message:'ESPN public scoreboard · '+(data.leagues?.[0]?.name||league),fetchedAt:new Date().toISOString()};cache.set(key,{time:Date.now(),value});return value}

const injuryCache=new Map();
const injuryLeagues=new Map([
  ['/api/nfl/injuries','football/nfl'],
  ['/api/nba/injuries','basketball/nba'],
  ['/api/mlb/injuries','baseball/mlb'],
  ['/api/college-football/injuries','football/college-football'],
  ['/api/mens-college-basketball/injuries','basketball/mens-college-basketball'],
]);
async function espnJson(url){
  const response=await fetch(url,{signal:AbortSignal.timeout(9000),headers:{accept:'application/json','user-agent':'SportsIQ-AI/1.0'}});
  if(!response.ok)throw Error('ESPN returned '+response.status);
  return response.json();
}
function normalizeInjury(item,league){
  const x=item?.injury||item||{}, athlete=x.athlete||item?.athlete||{};
  const details=x.details||{};
  const injury=[details.type,details.detail].filter(Boolean).join(' ')||
    x.location||x.bodyLocation||x.fantasy?.injuryType||
    (typeof x.type==='string'?x.type:'');
  const rawHeadshot=athlete.headshot;
  const headshot=typeof rawHeadshot==='string'?rawHeadshot:rawHeadshot?.href||(athlete.id?'https://a.espncdn.com/i/headshots/'+league.split('/')[1]+'/players/full/'+encodeURIComponent(athlete.id)+'.png':'');
  const status=x.status?.description||x.status?.name||x.status||x.fantasy?.status||'Reported';
  const statusText=String(status);
  const out=/^(out|inactive|suspended|suspension|injured reserve|ir|pup|nfi|physically unable to perform|non-football injury)(?:\b|$)/i.test(statusText);
  const active=/^(active|available|healthy|cleared)$/i.test(statusText);
  const hasInjury=Boolean(injury)&&!/^(undisclosed|unknown|personal|rest|suspension|not injury related|non-injury related|n\/a)(?:\b|$)/i.test(injury);
  if(!out&&(active||!hasInjury))return null;
  const description=[x.longComment,x.shortComment].find(comment=>typeof comment==='string'&&comment.trim())||'';
  const name=athlete.displayName||athlete.fullName||athlete.name||x.athleteName||'';
  if(!name)return null;
  const shortInjury=String(injury).replace(/[^a-zA-Z0-9 /-]/g,'').trim().split(/\s+/).slice(0,2).join(' ')||'Undisclosed';
  return {name,headshot:/^https:\/\//.test(headshot)?headshot:'',athleteId:String(athlete.id||''),
    position:athlete.position?.abbreviation||x.position?.abbreviation||'',status:statusText,out,description,
    injury:shortInjury==='Undisclosed'?'':shortInjury};
}
function extractInjuries(data,teamId,league){
  const raw=Array.isArray(data?.injuries)?data.injuries:Array.isArray(data?.items)?data.items:[];
  const rows=[];
  for(const group of raw){
    // League-wide reports group players by team; team-specific reports may be flat.
    const nested=Array.isArray(group.injuries)?group.injuries:Array.isArray(group.items)?group.items:null;
    const owner=String(group.team?.id||group.teamId||(nested?group.id:'')||'');
    if(nested){
      if(owner!==String(teamId))continue;
      rows.push(...nested);
    }else if(!owner||owner===String(teamId))rows.push(group);
  }
  const found=new Map();
  for(const rawItem of rows){
    const player=normalizeInjury(rawItem,league);
    if(player)found.set(player.athleteId||player.name,player);
  }
  return [...found.values()];
}
const leagueInjuryCache=new Map();
async function leagueInjuries(league){
  const cached=leagueInjuryCache.get(league);
  if(cached&&Date.now()-cached.time<300000)return cached.data;
  const data=await espnJson('https://site.api.espn.com/apis/site/v2/sports/'+league+'/injuries');
  leagueInjuryCache.set(league,{time:Date.now(),data});return data;
}
async function teamInjuries(id,league){
  const key=String(id);if(!/^\d{1,5}$/.test(key))throw Error('Invalid team ID');
  const cacheKey=league+key;
  const old=injuryCache.get(cacheKey);if(old&&Date.now()-old.time<300000)return old.value;
  let players=[],succeeded=false;
  try{
    const report=await leagueInjuries(league);
    if(Array.isArray(report?.injuries)||Array.isArray(report?.items)){players=extractInjuries(report,key,league);succeeded=true}
  }catch{/* Fall back to team report when ESPN league report is unavailable */}
  if(!succeeded){
    const report=await espnJson('https://site.api.espn.com/apis/site/v2/sports/'+league+'/teams/'+key+'/injuries');
    if(!Array.isArray(report?.injuries)&&!Array.isArray(report?.items))throw Error('No usable injury report');
    players=extractInjuries(report,key,league);
  }
  const value={available:true,players};injuryCache.set(cacheKey,{time:Date.now(),value});return value;
}
const scheduleCache = new Map();

async function teamSchedule(kind, league, team, season) {
  const key = [kind, league, team, season].join('/');
  const cached = scheduleCache.get(key);
  if (cached && Date.now() - cached.time < 3600000) return cached.events;
  const url = 'https://site.api.espn.com/apis/site/v2/sports/' +
    kind + '/' + league + '/teams/' + team + '/schedule?season=' + season;
  const response = await fetch(url, {signal: AbortSignal.timeout(12000)});
  if (!response.ok) throw Error('Schedule feed unavailable');
  const data = await response.json();
  if (!Array.isArray(data.events)) throw Error('Schedule feed unavailable');
  if (scheduleCache.size >= 512) scheduleCache.delete(scheduleCache.keys().next().value);
  scheduleCache.set(key, {time: Date.now(), events: data.events});
  return data.events;
}

async function matchupHistory(kind, league, game) {
  const cutoff = Math.min(Date.parse(game.date), Date.now());
  const year = new Date(cutoff).getUTCFullYear();
  const seasons = [year + 1, year, year - 1, year - 2, year - 3];
  const teams = [String(game.home.id), String(game.away.id)];
  const schedules = await Promise.allSettled(teams.flatMap(team =>
    seasons.map(season => teamSchedule(kind, league, team, season))));
  const completed = new Map();
  for (const schedule of schedules) {
    if (schedule.status !== 'fulfilled') continue;
    for (const event of schedule.value) {
      const competition = event.competitions?.[0];
      const date = Date.parse(competition?.date || event.date);
      if (!event.id || !(date < cutoff) || String(event.id) === String(game.id) ||
          !competition?.status?.type?.completed ||
          competition.status.type.state !== 'post') continue;
      const entries = competition.competitors || [];
      if (entries.length !== 2) continue;
      const scores = entries.map(entry => entry.score?.value ?? entry.score);
      if (scores.some(score => !['number', 'string'].includes(typeof score) ||
          String(score).trim() === '' || !Number.isFinite(Number(score)))) continue;
      const ids = entries.map(entry => String(entry.team?.id ?? entry.id));
      const [first, second] = scores.map(Number);
      completed.set(event.id, {date, ids, winner: first === second ? null : ids[first > second ? 0 : 1]});
    }
  }
  const events = [...completed.values()].sort((a, b) => b.date - a.date);
  const meetings = events.filter(event => teams.every(team => event.ids.includes(team)));
  const wins = teams.map(team => meetings.filter(event => event.winner === team).length);
  const recent = teams.map(team => {
    const sample = events.filter(event => event.ids.includes(team)).slice(0, 5);
    return {games: sample.length, wins: sample.filter(event => event.winner === team).length,
      draws: sample.filter(event => !event.winner).length};
  });
  const rates = recent.map(team => (team.wins + team.draws * .5) / team.games);
  const eligible = Date.parse(game.date) > Date.now() && !game.score;
  let pick = null;
  let basis = null;
  if (eligible && meetings.length >= 3 && wins[0] !== wins[1]) {
    pick = wins[0] > wins[1] ? 'home' : 'away';
    basis = 'head-to-head results';
  } else if (eligible && recent.every(team => team.games === 5) && rates[0] !== rates[1]) {
    pick = rates[0] > rates[1] ? 'home' : 'away';
    basis = 'last five completed games';
  }
  return {meetings: meetings.length, wins, recent, pick, basis, partial:
    schedules.some(schedule => schedule.status === 'rejected'), source: 'ESPN team schedules'};
}

let rimArchiveCache;
async function rimPilotArchive(){
  if(rimArchiveCache && Date.now()-rimArchiveCache.time<120000)return rimArchiveCache.data;
  try{
    const response=await fetch('https://raw.githubusercontent.com/I4CWLTH/SportsIQ-AI/main/nba-pilot.json',
      {signal:AbortSignal.timeout(6000)});
    if(!response.ok)throw Error('Pilot archive unavailable');
    rimArchiveCache={time:Date.now(),data:await response.json()};
  }catch{
    rimArchiveCache={time:Date.now(),data:rimArchiveCache?.data??
      JSON.parse(readFileSync(new URL('./nba-pilot.json',import.meta.url),'utf8'))};
  }
  return rimArchiveCache.data;
}

async function externalConsensus(sport,id,home,away){const providers=[{name:'ESPN matchup predictor',url:sport==='Football'?'https://www.espn.com/nfl/game/_/gameId/'+id:'https://www.espn.com/',pick:null,probability:null,verified:false},{name:'Dimers',url:'https://www.dimers.com/',pick:null,probability:null,verified:false},{name:'Machine Learning Ball',url:'https://machinelearningball.com/',pick:null,probability:null,verified:false},{name:'SlipTrack',url:'https://sliptrack.bet/',pick:null,probability:null,verified:false}];if(sport==='Football'&&/^\d{7,12}$/.test(id)){const ctrl=new AbortController(),timer=setTimeout(()=>ctrl.abort(),7000);try{const r=await fetch('https://site.api.espn.com/apis/site/v2/sports/football/nfl/summary?event='+id,{signal:ctrl.signal});if(r.ok){const data=await r.json(),v=Number(data.predictor?.homeTeam?.gameProjection);if(Number.isFinite(v)&&v>=0&&v<=100&&data.predictor?.homeTeam?.gameProjection!=null){providers[0].pick=v>=50?home:away;providers[0].probability=Math.round(Math.max(v,100-v)*10)/10;providers[0].verified=true;providers[0].checkedAt=new Date().toISOString()}}}catch{}finally{clearTimeout(timer)}}return {providers,checkedAt:new Date().toISOString(),note:'Only explicitly returned pregame predictions count; other providers require permitted data access.'}}
http.createServer(async(req,res)=>{const u=new URL(req.url,'http://localhost');
if(arenaPhotos.has(u.pathname)){
  res.writeHead(200,{'content-type':'image/webp','cache-control':'public, max-age=86400'});
  return res.end(arenaPhotos.get(u.pathname));
}
const send=(code,obj)=>{res.writeHead(code,{'content-type':'application/json; charset=utf-8','cache-control':'no-store'});res.end(JSON.stringify(obj))};
if(await practiceAccounts(req,res,u,send,games))return;
if(u.pathname==='/api/nba/team-quality-pilot'){
  const id=u.searchParams.get('id')||'';
  if(!/^\d{1,12}$/.test(id))return send(400,{error:'Invalid game ID'});
  try{
    const archive=await rimPilotArchive();
    return send(200,{metrics:archive.games?.[id]?.quality??{},evaluation:archive.quality_evaluation??{}});
  }catch{return send(503,{error:'Pilot data unavailable'})}
}
if(u.pathname==='/api/nba/rim-size-pilot'){
  const id=u.searchParams.get('id')||'';
  if(!/^\d{1,12}$/.test(id))return send(400,{error:'Invalid game ID'});
  try{
    const archive=await rimPilotArchive();
    const row=archive.games?.[id]?.rim_size;
    return send(200,{matchup:row?.matchup??null,evaluation:archive.rim_size_evaluation??{games:0,target:100}});
  }catch{return send(503,{error:'Pilot data unavailable'})}
}
const basketballPlayers=u.pathname.match(/^\/api\/(nba|mens-college-basketball)\/(roster|player-stats)$/);
if(basketballPlayers?.[2]==='player-stats'){
  const id=u.searchParams.get('player')||'';
  if(!/^\d{1,12}$/.test(id))return send(400,{error:'Invalid player ID'});
  try{
    const data=await espnJson('https://site.api.espn.com/apis/common/v3/sports/basketball/'+basketballPlayers[1]+'/athletes/'+id+'/overview');
    const stats=data.statistics;
    const split=stats?.splits?.find(row=>row.displayName==='Regular Season')||
      stats?.splits?.filter(row=>/^\d{4}/.test(row.displayName)).sort((a,b)=>b.displayName.localeCompare(a.displayName))[0];
    const labels=['GP','MIN','PTS','REB','AST','STL','BLK','FG%'];
    return send(200,{period:split?.displayName||'',stats:labels.flatMap(label=>{
      const value=split?.stats?.[stats.labels?.indexOf(label)];
      return value==null?[]:[{label,value}];
    })});
  }catch{return send(502,{error:'ESPN player stats unavailable'})}
}
if(basketballPlayers?.[2]==='roster'){
  const id=u.searchParams.get('team')||'';
  if(!/^\d{1,8}$/.test(id))return send(400,{error:'Invalid team ID'});
  try{
    const data=await espnJson('https://site.api.espn.com/apis/site/v2/sports/basketball/'+basketballPlayers[1]+'/teams/'+id+'/roster');
    if(!Array.isArray(data.athletes))throw Error('Roster unavailable');
    const players=data.athletes.flatMap(player=>Array.isArray(player.items)?player.items:[player])
      .filter(player=>player.displayName||player.fullName).map(player=>({
        id:String(player.id||''),
        name:player.displayName||player.fullName,
        position:player.position?.abbreviation||'',
        heightInches:Number.isFinite(player.height)?player.height:null,
        jersey:player.jersey||'',
        headshot:player.headshot?.href||'',
      }));
    return send(200,{players});
  }catch{return send(502,{error:'ESPN roster unavailable'})}
}if(injuryLeagues.has(u.pathname)){const league=injuryLeagues.get(u.pathname);const ids=[u.searchParams.get('away'),u.searchParams.get('home')];if(ids.some(x=>!/^\d{1,5}$/.test(x||'')))return send(400,{error:'Invalid team IDs'});const teams=await Promise.all(ids.map(async id=>{try{return{id,...await teamInjuries(id,league)}}catch{return{id,available:false,players:[]}}}));return send(200,{teams:teams.map((t,i)=>({...t,name:i===0?'Away team':'Home team'})),source:'ESPN injury reports',fetchedAt:new Date().toISOString()})}if(u.pathname==='/api/consensus'){const sport=u.searchParams.get('sport')||'',id=u.searchParams.get('id')||'',home=u.searchParams.get('home')||'',away=u.searchParams.get('away')||'';if(!sports.includes(sport)||!/^\d{1,12}$/.test(id)||!home||!away||home.length>100||away.length>100)return send(400,{error:'Invalid matchup'});return send(200,await externalConsensus(u.searchParams.get('level')==='college'?'':sport,id,home,away))}if(u.pathname==='/health')return send(200,{status:'ok'});if(u.pathname==='/api/sports')return send(200,{sports,liveData:true,provider:'ESPN public scoreboard',note:'Cricket unavailable'});if(u.pathname==='/api/matchup-history'){
  const sport=u.searchParams.get('sport');
  const level=u.searchParams.get('level');
  const date=u.searchParams.get('date')||'';
  const id=u.searchParams.get('id')||'';
  const feeds=level==='college'?collegeConfig:config;
  if (!['pro','college'].includes(level)||!Object.hasOwn(feeds,sport)||
      !/^\d{4}-\d{2}-\d{2}$/.test(date)||!/^\d{1,12}$/.test(id)) {
    return send(400,{error:'Invalid matchup'});
  }
  try {
    const slate=await games(sport,date,level);
    const game=slate.games.find(game=>String(game.id)===id);
    if (!game || ![game.home.id,game.away.id].every(team=>/^\d{1,8}$/.test(String(team)))) {
      return send(404,{error:'Matchup unavailable'});
    }
    const [kind,league]=feeds[sport];
    return send(200,await matchupHistory(kind,league,game));
  } catch {
    return send(502,{error:'Historical results temporarily unavailable'});
  }
}if(u.pathname==='/api/game-status'){
  const id=u.searchParams.get('id')||'',sport=u.searchParams.get('sport')||'',level=u.searchParams.get('level')||'';
  const leagues=level==='college'?collegeConfig:config;
  if(!/^\d{1,12}$/.test(id)||!['pro','college'].includes(level)||!Object.hasOwn(leagues,sport))return send(400,{error:'Invalid matchup'});
  const [category,league]=leagues[sport];
  try{
    const data=await espnJson('https://site.api.espn.com/apis/site/v2/sports/'+category+'/'+league+'/summary?event='+id);
    const game=data.header?.competitions?.find(entry=>String(entry.id)===id);
    const home=game?.competitors?.find(team=>team.homeAway==='home');
    const away=game?.competitors?.find(team=>team.homeAway==='away');
    const state=game?.status?.type?.state;
    if(!home||!away||!state||!Number.isFinite(Date.parse(game.date)))return send(502,{error:'ESPN matchup status unavailable'});
    const type=game.status.type;
    const recapLeaders=state==='post'?(data.leaders||[]).flatMap(group=>{
      const lead=(group.leaders||[]).find(stat=>['points','passingYards','rushingYards','receivingYards','hits','goals'].includes(stat.name));
      const player=lead?.leaders?.[0];
      return player?.athlete?.displayName&&player.displayValue?[{
        teamId:String(group.team?.id||''),name:player.athlete.displayName,
        stat:lead.displayName,value:player.displayValue,
      }]:[];
    }):[];
    return send(200,{id,date:game.date,state,status:type.description,
      finish:type.shortDetail||type.detail||'',period:game.status.period,recapLeaders,
      homeId:String(home.team?.id||''),awayId:String(away.team?.id||''),
      home:{name:home.team?.displayName},away:{name:away.team?.displayName},
      score:state==='post'?away.score+' – '+home.score:''});
  }catch{return send(502,{error:'ESPN matchup status unavailable'})}
}if(u.pathname==='/api/games'){try{const sport=u.searchParams.get('sport')||'Basketball';const date=u.searchParams.get('date')||new Date().toISOString().slice(0,10);const level=u.searchParams.get('level')||'pro';if(!['pro','college'].includes(level))return send(400,{error:'Invalid competition level'});return send(200,await games(sport,date,level))}catch(e){return send(502,{error:'Unable to retrieve verified data: '+e.message})}}res.writeHead(200,{'content-type':'text/html; charset=utf-8'});res.end(html)}).listen(process.env.PORT||10000,'0.0.0.0');

startNbaPracticeAutoPicks(games, async () => {
  const response = await fetch(
    'https://raw.githubusercontent.com/I4CWLTH/SportsIQ-AI/main/predictions.json',
    {signal: AbortSignal.timeout(10000)}
  );
  if (!response.ok) throw new Error('Saved predictions are unavailable');
  return response.json();
});
