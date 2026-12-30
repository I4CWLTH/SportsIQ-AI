import {test} from 'node:test';
import assert from 'node:assert/strict';
import {adaptivePick, impactSignals, MODEL_VERSION} from '../nba-adaptive.js';
const tip='2026-12-20T00:00:00Z', at='2026-12-19T12:00:00Z', cutoff=Date.parse('2026-12-19T15:00:00Z');
const game=(p=.5)=>({id:'1',date:tip,state:'pre',away:{id:'A'},home:{id:'H'},probability:p});
const snapshot={at,teams:[{id:'A'},{id:'H'}],baseline:.5,features:{}};
function fixture(extra={}, completed={}){return {games:{1:{tip,initial:snapshot,latest:snapshot,...extra}},completed,adaptive_policy:{}};}
const refined=value=>({at,baseline:.5,value});
const q=(adjusted)=>({at,baseline:.5,adjusted});
test('star vs reserve injury impact, provisional high tier active before qualification',()=>{
 const big=game(),small=game();
 adaptivePick(big,fixture({refined:{injury_impact_v2:refined(.9)}}),cutoff);
 adaptivePick(small,fixture({refined:{injury_impact_v2:refined(.05)}}),cutoff);
 assert.ok(big.probability>small.probability && small.probability>.5);
 assert.equal(big.adaptive.version,MODEL_VERSION);
 assert.equal(big.adaptive.signals.injury_impact_v2.weight,3);
 assert.equal(big.adaptive.signals.injury_impact_v2.provisional,true);
 assert.equal(big.adaptive.signals.injury_impact_v2.qualified,true);
 assert.equal(big.adaptive.signals.injury_impact_v2.empiricallyQualified,false);
});
test('interior height favors taller available interior and shares a cap with matchup',()=>{
 const g=game(),a=fixture({rim_size:{at,matchup:{away:80,home:85}},quality:{matchup_advantage:q(.55)}});
 adaptivePick(g,a,cutoff);
 const s=g.adaptive.signals;
 assert.ok(s.rim_size.delta>0 && s.rim_size.weight===3);
 assert.ok(s.rim_size.delta+s.matchup_advantage.delta<=.060000001);
 assert.ok(g.probability>.5);
});
test('road games and back-to-back rest signal favor rested home team only from known prior games',()=>{
 const completed={
 old:{tip:'2026-12-10T00:00Z',result_at:'2026-12-10T04:00Z',teams:['H','X']},
 a1:{tip:'2026-12-16T00:00Z',result_at:'2026-12-16T04:00Z',teams:['A','X']},
 a2:{tip:'2026-12-18T00:00Z',result_at:'2026-12-18T04:00Z',teams:['A','Y']},
 h1:{tip:'2026-12-15T00:00Z',result_at:'2026-12-15T04:00Z',teams:['X','H']},
 h2:{tip:'2026-12-17T00:00Z',result_at:'2026-12-17T04:00Z',teams:['Y','H']},
 future:{tip:'2026-12-19T16:00Z',result_at:'2026-12-19T20:00Z',teams:['H','Z']}
 };
 const g=game(),a=fixture({refined:{fatigue_v2:refined(.45)}},completed);
 adaptivePick(g,a,cutoff);
 assert.ok(g.probability>.5);
 assert.equal(g.adaptive.signals.fatigue_v2.roadLoad.away.away,2);
 assert.equal(g.adaptive.signals.fatigue_v2.roadLoad.home.away,0);
});
test('missing, future, stale and mismatched-team samples are unavailable; missing refresh cannot resurrect stale injury',()=>{
 const g=game(),a=fixture({refined:{injury_impact_v2:refined(.9),fatigue_v2:{...refined(.8),at:'2026-12-20T01:00Z'},recent_form_v2:{...refined(.9),at:'2026-12-14T12:00Z'}},
 weighted_latest:{at:'2026-12-19T13:00Z',injury_impact_v2:null,rim_size:null}});
 adaptivePick(g,a,cutoff);assert.equal(g.probability,.5);
 assert.equal(g.adaptive.signals.injury_impact_v2.available,false);
 assert.equal(g.adaptive.signals.fatigue_v2.available,false);
 assert.equal(g.adaptive.signals.recent_form_v2.available,false);
 const bad=game();bad.home.id='B';adaptivePick(bad,fixture({refined:{injury_impact_v2:refined(.9)}}),cutoff);
 assert.equal(bad.probability,.5);
});
test('global cap, probability bounds, attribution sum, and archive immutability',()=>{
 const g=game(.93),a=fixture({rim_size:{at,matchup:{away:78,home:85}},refined:{injury_impact_v2:refined(3),fatigue_v2:refined(3),recent_form_v2:refined(3)},quality:{net_rating:q(.6),matchup_advantage:q(.6),schedule_strength:q(.6),shooting_efficiency:q(.6)}});
 const before=JSON.stringify(a);adaptivePick(g,a,cutoff);
 assert.ok(g.probability<=.95);assert.ok(g.adaptive.correction<=.12);
 assert.ok(Math.abs(Object.values(g.adaptive.signals).reduce((s,r)=>s+(r.used?r.delta:0),0)+g.adaptive.shadow.correction-g.adaptive.correction)<1e-9);
 assert.equal(JSON.stringify(a),before);
 const normal=game(.5);adaptivePick(normal,a,cutoff);assert.ok(normal.probability<=.62+1e-9);
 const final={...game(),state:'post'};adaptivePick(final,a,cutoff);assert.equal(final.adaptive,undefined);
});
test('fresh market participates at low weight before qualification; stale markets do not',()=>{
 const a=fixture();a.games[1].latest={...snapshot,features:{market:.3}};
 const g=game();adaptivePick(g,a,cutoff);assert.ok(g.adaptive.signals.market.used);
 assert.equal(g.adaptive.signals.market.qualified,true);
 assert.equal(g.adaptive.signals.market.empiricallyQualified,false);
 assert.ok(g.adaptive.signals.market.delta<=.01+1e-9);
 a.adaptive_policy.market={weight:1,tier:'Low'};
 adaptivePick(g,a,cutoff);assert.ok(g.adaptive.signals.market.used);assert.equal(g.adaptive.signals.market.qualified,true);
 assert.equal(g.adaptive.signals.market.empiricallyQualified,true);
 assert.ok(g.adaptive.signals.market.delta<=.01+1e-9);
 const stale=fixture();stale.games[1].latest={...snapshot,at:'2026-12-17T12:00Z',features:{market:.3}};
 const h=game();adaptivePick(h,stale,cutoff);assert.equal(h.adaptive.signals.market.available,false);
});
test('all twelve NBA inputs can influence the same pregame selection without qualification',()=>{
 const g=game(.49);
 g.factors={recordEdge:-.035,homeEdge:.025};
 const a=fixture({
  latest:{...snapshot,baseline:.49,features:{market:.2},shadow_probability:.8},
  refined:{injury_impact_v2:refined(.4),fatigue_v2:refined(.3),recent_form_v2:refined(.3)},
  rim_size:{at,matchup:{away:80,home:81}},
  quality:{matchup_advantage:q(.52),net_rating:q(.53),schedule_strength:q(.52),shooting_efficiency:q(.52)}
 });
 adaptivePick(g,a,cutoff);
 assert.equal(Object.keys(g.adaptive.signals).length,9);
 assert.ok(Object.values(g.adaptive.signals).every(s=>s.used&&s.weight>0&&s.delta>0));
 assert.equal(g.adaptive.shadow.used,true);assert.equal(g.adaptive.shadow.weight,.05);
 assert.equal(g.adaptive.shadow.qualified,false);
 assert.equal(g.baselineProbability,.49);assert.ok(g.probability>.5);
 const total=2+Object.values(g.adaptive.signals).filter(s=>s.used).length+Number(g.adaptive.shadow.used);
 assert.equal(total,12);
 const first=g.probability;adaptivePick(g,a,cutoff);assert.equal(g.probability,first);
});

