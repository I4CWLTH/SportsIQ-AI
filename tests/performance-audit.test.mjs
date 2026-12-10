import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import vm from 'node:vm';
const html=readFileSync(new URL('../index.html',import.meta.url),'utf8');
const script=html.match(/<script>([\s\S]*?)<\/script>/)[1];
new vm.Script(script);
const section=script.slice(script.indexOf('// Performance Audit:'),script.indexOf('function updateView(){'));
const rows={
  'Basketball/pro/1':{result:'Yes'},'Basketball/pro/2':{result:'No'},
  'Basketball/pro/3':{result:null},'Basketball/pro/4':{result:'Draw'},
  'Basketball/pro/5':{result:'Other'},'Basketball/college/1':{result:'Yes'},
  'Football/pro/1':{result:'No'},'Football/pro/2':{result:'Yes'}
};
function setup(fetcher){
  const panel={textContent:''};
  const ctx=vm.createContext({active:'Basketball',level:'pro',document:{getElementById:()=>panel},fetch:fetcher});
  vm.runInContext(section,ctx);
  return {ctx,panel};
}
test('audit grades only saved correct/incorrect predictions of chosen league',async()=>{
  const {ctx,panel}=setup(async()=>({ok:true,json:async()=>rows}));
  await ctx.loadPerformanceAudit();
  assert.match(panel.textContent,/50\.0% accuracy · 5 saved · 1 correct · 1 incorrect · 1 pending · 1 drawn · 1 other/);
  ctx.level='college';await ctx.loadPerformanceAudit();
  assert.match(panel.textContent,/100\.0% accuracy · 1 saved/);
  ctx.active='Baseball';await ctx.loadPerformanceAudit();
  assert.match(panel.textContent,/No saved AI predictions/);
});
test('pending-only and failed archive are not presented as zero accuracy',async()=>{
  const {ctx,panel}=setup(async()=>({ok:true,json:async()=>({'Basketball/pro/1':{result:null}})}));
  await ctx.loadPerformanceAudit();
  assert.match(panel.textContent,/Accuracy pending first graded pick/);
  ctx.fetch=async()=>({ok:false});
  await ctx.loadPerformanceAudit();
  assert.match(panel.textContent,/temporarily unavailable/);
});
test('late response for previous sport cannot overwrite current audit',async()=>{
  const requests=[];
  const {ctx,panel}=setup(()=>new Promise(resolve=>requests.push(resolve)));
  const old=ctx.loadPerformanceAudit();
  ctx.active='Football';
  const next=ctx.loadPerformanceAudit();
  requests[1]({ok:true,json:async()=>rows});await next;
  requests[0]({ok:true,json:async()=>rows});await old;
  assert.match(panel.textContent,/Football · Professional · 50\.0% accuracy · 2 saved/);
});
