import test from 'node:test';
import assert from 'node:assert/strict';
import {mkdtempSync, mkdirSync, copyFileSync, writeFileSync, rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {spawnSync} from 'node:child_process';
import {adaptivePick} from '../nba-adaptive.js';

const now = Date.now();
const at = offset => new Date(now + offset).toISOString();
const hour = 3600000;
const game = () => ({id:'new', state:'pre', date:at(hour), away:{id:'A'}, home:{id:'H'}, probability:.49});
const archive = (n=30, better=true) => {
  const games = {};
  for(let i=0;i<n;i++) games[i] = {tip:at(-3*hour),result_at:at(-2*hour),result:1,
    latest:{at:at(-4*hour),baseline:.49,shadow_probability:better?.9:.1}};
  games.new = {latest:{at:at(-hour),shadow_probability:.9,teams:[{id:'A'},{id:'H'}]}};
  return {games,adaptive_policy:{rim_size:{weight:0,tier:'Pilot'}}};
};
const close = (actual, expected) => assert.ok(Math.abs(actual-expected)<1e-10, actual+' != '+expected);

test('validated model participates and can change the selected winner',()=>{
  const g=game();adaptivePick(g,archive(),now);
  close(g.probability,.531);assert.equal(g.adaptive.shadow.used,true);
  assert.equal(g.adaptive.shadow.weight,.1);assert.equal(g.baselineProbability,.49);
});
test('unvalidated or underperforming model has a smaller provisional weight; invalid snapshots remain excluded',()=>{
  for(const a of [archive(24),archive(30,false)]){
    const g=game();adaptivePick(g,a,now);
    close(g.probability,.5105);assert.equal(g.adaptive.shadow.used,true);
    assert.equal(g.adaptive.shadow.weight,.05);assert.equal(g.adaptive.shadow.qualified,false);
  }
  const cases=[archive(),archive(),archive()];
  cases[0].games.new.latest.at=at(-25*hour);
  cases[1].games.new.latest.at=at(2*hour);
  cases[2].games.new.latest.teams.reverse();
  for(const a of cases){const g=game();adaptivePick(g,a,now);close(g.probability,.49);assert.equal(g.adaptive.shadow.used,false);}
});
test('a completed game known only later cannot qualify the model',()=>{
  const a=archive(25);a.games[0].result_at=at(hour);
  const g=game();adaptivePick(g,a,now);assert.equal(g.adaptive.shadow.validationGames,24);assert.equal(g.adaptive.shadow.qualified,false);close(g.probability,.5105);
});
test('provisional and qualified height signals both contribute, qualification remains distinct',()=>{
  const a=archive(0);
  a.games.new.rim_size={at:at(-hour),baseline:.49,matchup:{away:80,home:81}};
  const g=game();adaptivePick(g,a,now);assert.equal(g.adaptive.signals.rim_size.used,true);
  assert.equal(g.adaptive.signals.rim_size.qualified,false);
  a.adaptive_policy.rim_size={weight:3,tier:'High'};
  const h=game();adaptivePick(h,a,now);close(h.probability,g.probability);
  assert.equal(h.adaptive.signals.rim_size.qualified,true);
});
test('CLI reuses current local archive and does not double-apply old API correction',()=>{
  const dir=mkdtempSync(join(tmpdir(),'sportsiq-adaptive-'));
  try{
    mkdirSync(join(dir,'scripts'));
    writeFileSync(join(dir,'package.json'),'{"type":"module"}');
    copyFileSync(new URL('../nba-adaptive.js',import.meta.url),join(dir,'nba-adaptive.js'));
    copyFileSync(new URL('../scripts/apply_nba_adaptive.mjs',import.meta.url),join(dir,'scripts/apply_nba_adaptive.mjs'));
    writeFileSync(join(dir,'nba-pilot.json'),JSON.stringify(archive()));
    const pre={...game(),probability:.53,baselineProbability:.49,adaptive:{stale:true}};
    const post={...game(),state:'post',probability:null};
    const run=spawnSync(process.execPath,[join(dir,'scripts/apply_nba_adaptive.mjs')],{input:JSON.stringify([pre,post]),encoding:'utf8'});
    assert.equal(run.status,0,run.stderr);const [output,unchanged]=JSON.parse(run.stdout);
    close(output.probability,.531);assert.equal(output.adaptive.shadow.used,true);assert.deepEqual(unchanged,post);
  } finally {rmSync(dir,{recursive:true,force:true});}
});
