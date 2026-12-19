import {test} from 'node:test';
import assert from 'node:assert/strict';
import {americanOdds,extractPregameMoneyline,freezeOddsShadow,settleMoneylineCents,summarizeOddsShadow} from '../odds-shadow.js';

const tip='2026-12-18T00:00:00.000Z', observed='2026-12-17T20:59:05.000Z', placed='2026-12-17T21:00:00.000Z';
const event={id:'123456',date:tip,status:{type:{state:'pre'}},competitions:[{
  odds:[{provider:{name:'Example sportsbook'},moneyline:{home:{close:{odds:'-333'}},away:{close:{odds:'+260'}}}}]
}]};
const ticket={source:'nba-auto-pick',ticketId:'practice-1',date:'2026-12-17',gameId:'123456',
  side:'home',pick:'Home',units:10,placedAt:placed,kickoff:tip};
const pick={recorded:'2026-12-17T08:00:00.000Z',model:'adaptive',qualified_signals:['market'],
  probability:.78,baseline_probability:.72,shadow_weight:.1};
const quote=extractPregameMoneyline(event,observed);
const shadow=freezeOddsShadow(quote,ticket,pick);
test('American odds validation, favorite and underdog payout, loss, push and pending',()=>{
  assert.equal(americanOdds('−333'),-333);
  assert.equal(americanOdds('EVEN'),100);
  for(const v of [null,'',0,'-99',99,1.5,Infinity,{},'1e3'])assert.equal(americanOdds(v),null);
  assert.equal(settleMoneylineCents(10,-333,'win'),300);
  assert.equal(settleMoneylineCents(10,200,'win'),2000);
  assert.equal(settleMoneylineCents(10,-333,'loss'),-1000);
  assert.equal(settleMoneylineCents(10,-333,'push'),0);
  assert.equal(settleMoneylineCents(10,-333,null),null);
});
test('verified two-sided odds extraction and freeze before tip with provenance',()=>{
  assert.equal(quote.book,'Example sportsbook');
  assert.equal(shadow.status,'quoted');
  assert.equal(shadow.selectedOdds,-333);
  assert.equal(shadow.prediction.recordedAt,pick.recorded);
  assert.match(shadow.prediction.fingerprint,/^[a-f0-9]{64}$/);
  assert.equal(freezeOddsShadow(quote,{...ticket,side:'away'},pick).selectedOdds,260);
  assert.equal(extractPregameMoneyline({...event,status:{type:{state:'post'}}},observed),null);
  assert.equal(extractPregameMoneyline(event,tip),null);
  assert.equal(extractPregameMoneyline({...event,competitions:[{odds:[{provider:{name:'X'},details:'Home -4.5'}]}]},observed),null);
  const fallback={...event,competitions:[{odds:[{provider:{name:'X'},homeTeamOdds:{moneyLine:-110},awayTeamOdds:{moneyLine:+100}}]}]};
  assert.equal(extractPregameMoneyline(fallback,observed).home,-110);
});
test('rejects missing, stale, future, wrong-game and post-tip quote or placement',()=>{
  assert.equal(freezeOddsShadow(null,ticket,pick).reason,'no-pregame-quote');
  assert.equal(freezeOddsShadow({...quote,observedAt:'2026-12-17T20:50:00Z'},ticket,pick).reason,'stale-quote');
  assert.equal(freezeOddsShadow({...quote,observedAt:'2026-12-17T21:01:00Z'},ticket,pick).reason,'invalid-timestamp');
  assert.equal(freezeOddsShadow({...quote,gameId:'wrong'},ticket,pick).reason,'game-mismatch');
  assert.equal(freezeOddsShadow(quote,{...ticket,placedAt:tip},pick).reason,'invalid-timestamp');
});
test('same-cohort ledger ignores legacy, manually placed, imported, cancelled and missing quotes',()=>{
  const oddsRow={...ticket,oddsShadow:shadow};
  const rows=[{...oddsRow,result:'win'},{...oddsRow,result:'loss'},{...oddsRow,result:'push'},
    {...oddsRow},{...oddsRow,oddsShadow:freezeOddsShadow(null,ticket,pick)},
    {...ticket,result:'win'},{...oddsRow,result:'win',imported:true},
    {...oddsRow,result:'win',source:'manual'},{...oddsRow,canceledAt:placed}];
  const before=JSON.stringify(rows);
  const summary=summarizeOddsShadow(rows);
  assert.equal(summary.tracked,5);assert.equal(summary.quoted,4);assert.equal(summary.unavailable,1);
  assert.equal(summary.settled,3);assert.equal(summary.pending,1);
  assert.equal(summary.fixedNetCents,0);assert.equal(summary.oddsNetCents,-700);
  assert.equal(summary.stakeCents,3000);assert.equal(summary.roi,-700/3000);
  assert.equal(JSON.stringify(rows),before);
  assert.equal(summarizeOddsShadow([ticket]).roi,null);
});

test('weighted model provenance is frozen without changing payout logic',()=>{
 const weighted={...pick,model_version:'nba-impact-weighted-v2',weighted_signals:{rim_size:{weight:3,delta:.025,qualified:false},bad:{weight:7,delta:4}}};
 const s=freezeOddsShadow(quote,ticket,weighted);
 assert.equal(s.prediction.modelVersion,'nba-impact-weighted-v2');
 assert.deepEqual(s.prediction.weightedSignals,{rim_size:{weight:3,delta:.025,qualified:false}});
 assert.equal(s.selectedOdds,shadow.selectedOdds);
 assert.notEqual(s.prediction.fingerprint,shadow.prediction.fingerprint);
});
