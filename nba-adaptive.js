// NBA weighted scoring v3: all twelve inputs participate when valid pregame evidence exists; qualification is tracked separately.
// A metric's tier caps its influence; its observed magnitude and direction determine the actual effect.
export const MODEL_VERSION = 'nba-impact-weighted-v4';
const finite = Number.isFinite;
const clamp = (x, lo, hi) => Math.max(lo, Math.min(hi, x));
const bounded = (x, cap) => finite(x) ? clamp(x, -cap, cap) : null;
const delta = row => finite(row?.adjusted) && finite(row?.baseline) ? row.adjusted-row.baseline : null;
const HOUR = 3600000;

function roadLoad(archive, game, cutoff) {
  // Designated away games are a road-load proxy, NOT actual travel miles.
  const week = Date.parse(game.date)-7*24*HOUR;
  const history = Object.values(archive?.completed??{}).filter(r =>
    Array.isArray(r.teams) && r.teams.length===2 && Date.parse(r.tip)<cutoff &&
    Date.parse(r.result_at)<cutoff);
  if (!history.some(r=>Date.parse(r.tip)<=week)) return null;
  const teamLoad = id => {
    const rows=history.filter(r=>r.teams.some(t=>String(t)===String(id)) && Date.parse(r.tip)>=week)
      .sort((a,b)=>Date.parse(b.tip)-Date.parse(a.tip));
    // Avoid interpreting incomplete coverage as zero road games.
    if(rows.length<2)return null;
    const away=rows.filter(r=>String(r.teams[0])===String(id)).length;
    let streak=0;
    for(const r of rows){if(String(r.teams[0])!==String(id))break;streak++;}
    return {away,streak};
  };
  const a=teamLoad(game.away?.id), h=teamLoad(game.home?.id);
  if(!a||!h)return null;
  return {delta:bounded(.006*(a.away-h.away)+.004*(a.streak-h.streak),.025),away:a,home:h};
}

export function impactSignals(game, archive, now=Date.now()){
  const entry=archive?.games?.[game.id];
  const cutoff=Math.min(now,Date.parse(game.date));
  const policy=archive?.adaptive_policy??{};
  const pregame=row=>row?.at && finite(Date.parse(row.at)) && Date.parse(row.at)<cutoff;
  const match=row=>pregame(row) && String(row.teams?.[0]?.id)===String(game.away?.id)
    && String(row.teams?.[1]?.id)===String(game.home?.id);
  const matched=match(entry?.initial)||match(entry?.latest);
  const read=(row,age=72)=>matched&&pregame(row)&&cutoff-Date.parse(row.at)<=age*HOUR?row:null;
  const latestWeighted=matched&&pregame(entry?.weighted_latest)?entry.weighted_latest:null;
  // A refreshed snapshot may explicitly mark a measurement unavailable. Never fall back to stale data then.
  const injury=latestWeighted?read(latestWeighted.injury_impact_v2,54):read(entry?.refined?.injury_impact_v2,54);
  const rim=latestWeighted?read(latestWeighted.rim_size,54):read(entry?.rim_size,54);
  const fatigue=read(entry?.refined?.fatigue_v2), recent=read(entry?.refined?.recent_form_v2);
  const road=matched?roadLoad(archive,game,cutoff):null;
  const q=key=>read(entry?.quality?.[key]);
  const marketRow=[entry?.latest,entry?.initial].find(r=>match(r)&&cutoff-Date.parse(r.at)<=24*HOUR
    &&finite(r.features?.market)&&Math.abs(r.features.market)<=.5&&finite(r.baseline)&&r.baseline>=0&&r.baseline<=1);
  const evidence={};
  const add=(key,weight,raw,cap,group,extra={})=>{
    const validation=policy[key]??{};
    const available=finite(raw);
    const contribution=available ? bounded(raw*weight,cap) : null;
    const used=available&&Math.abs(contribution)>=.0005;
    evidence[key]={...validation,validationTier:validation.tier??'Pilot',
      qualified:available,empiricallyQualified:[1,2,3].includes(validation.weight),weight,tier:['','Low','Medium','High'][weight],
      provisional:!([1,2,3].includes(validation.weight)),available,used,
      delta:used?contribution:available?0:null,group,...extra};
  };
  // 3 = high impact. A star's replacement-adjusted production loss matters more than a reserve's.
  add('injury_impact_v2',3,finite(injury?.value)? .025*injury.value:null,.06,'injury');
  // Rest and schedule congestion are already in fatigue; road load is grouped, not an extra independent vote.
  const f=finite(fatigue?.value)? .022*fatigue.value:null;
  add('fatigue_v2',3,finite(f)||road? (f??0)+(road?.delta??0)/3:null,.055,'fatigue',
    {roadLoad:road,restMeasured:finite(f)});
  const height=finite(rim?.matchup?.home)&&finite(rim?.matchup?.away)?rim.matchup.home-rim.matchup.away:null;
  add('rim_size',3,finite(height)? .006667*height:null,.06,'interior',{heightGapInches:height});
  // Height and paint/rebounding overlap: cap the shared group rather than counting each edge as independent.
  add('matchup_advantage',2,finite(delta(q('matchup_advantage')))? .40*delta(q('matchup_advantage')):null,.025,'interior');
  add('net_rating',2,finite(delta(q('net_rating')))? .40*delta(q('net_rating')):null,.04,'performance');
  add('recent_form_v2',2,finite(recent?.value)? .013*recent.value:null,.026,'performance');
  add('shooting_efficiency',1,finite(delta(q('shooting_efficiency')))? .30*delta(q('shooting_efficiency')):null,.015,'context');
  add('schedule_strength',1,finite(delta(q('schedule_strength')))? .30*delta(q('schedule_strength')):null,.01,'context');
  const market=marketRow?.features?.market;
  // A valid fresh moneyline is always a low-weight input; empirical qualification is reported, not required to participate.
  const marketDelta=finite(market)&&finite(marketRow?.baseline)
    ? .10*(.5+market-marketRow.baseline):null;
  add('market',1,marketDelta,.01,'context');
  // Cap absolute group exposure so correlated evidence cannot inflate certainty.
  const groupCaps={injury:.06,fatigue:.055,interior:.06,performance:.04,context:.025};
  for(const [group,cap] of Object.entries(groupCaps)){
    const members=Object.values(evidence).filter(r=>r.used&&r.group===group);
    const exposure=members.reduce((s,r)=>s+Math.abs(r.delta),0);
    if(exposure>cap)for(const r of members)r.delta*=cap/exposure;
  }
  const sum=Object.values(evidence).reduce((s,r)=>s+(r.used?r.delta:0),0);
  return {evidence,correction:sum};
}

export function adaptivePick(game, archive, now=Date.now()){
  if(game.state!=='pre'||!finite(game.probability)||!finite(Date.parse(game.date)))return;
  if(!archive?.games)return;
  const base=finite(game.baselineProbability)?game.baselineProbability:game.probability;
  game.baselineProbability=base;
  const entry=archive.games[game.id];
  const {evidence,correction}=impactSignals(game,archive,now);
  // Evaluate the 10% qualified blend against frozen pregame baselines; use a bounded 5% provisional blend otherwise.
  // Only completed games known before this prediction may qualify the blend.
  const tip=Date.parse(game.date);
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
  const latest=[entry?.latest,entry?.initial].find(row=>{
    const observed=Date.parse(row?.at);
    return String(row?.teams?.[0]?.id)===String(game.away.id)
      &&String(row?.teams?.[1]?.id)===String(game.home.id)
      &&finite(row?.shadow_probability)&&row.shadow_probability>=0&&row.shadow_probability<=1
      &&finite(observed)&&observed<cutoff&&cutoff-observed<=24*HOUR;
  });
  const usable=Boolean(latest);
  const shadowWeight=usable?(eligible?.1:.05):0;
  const aiCorrection=usable?shadowWeight*(latest.shadow_probability-base):0;

  const combined=correction+aiCorrection;
  const boundedCorrection=clamp(combined,-.12,.12);
  const final=clamp(base+boundedCorrection,.05,.95);
  const factor=combined===0?1:(final-base)/combined;
  for(const row of Object.values(evidence))if(row.used)row.delta*=factor;
  game.probability=final;
  game.adaptive={version:MODEL_VERSION,signals:evidence,correction:final-base,baseline:base,
    provisional:true,maxCorrection:.12,
    shadow:{used:usable,weight:shadowWeight,probability:usable?latest.shadow_probability:null,
      correction:aiCorrection*factor,validationGames:graded.length,eligible,qualified:eligible,provisional:!eligible,
      baselineBrier:graded.length?baseLoss/graded.length:null,
      blendBrier:graded.length?blendLoss/graded.length:null}};
}
