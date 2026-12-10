// Apply only qualified signals with actual pregame snapshots. Keep a separate baseline for grading.
export function adaptivePick(game, archive, now=Date.now()){
  if(game.state!=='pre'||!Number.isFinite(game.probability))return;
  const entry=archive?.games?.[game.id], policy=archive?.adaptive_policy;
  if(!policy)return;
  const base=game.probability;
  game.baselineProbability=base;
  const initial=entry?.initial, f=initial?.features??{}, samples=entry?.quality??{};
  const finite=Number.isFinite;
  const cutoffTime=Math.min(now,Date.parse(game.date));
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
    values[key]=finite(sample?.value)&&Date.parse(sample.at)<Math.min(now,Date.parse(game.date))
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
