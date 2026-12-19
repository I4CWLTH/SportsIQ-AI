// Independent paper-only NBA moneyline settlement. Never used by the picker.
import {createHash} from 'node:crypto';
const SCHEMA = 1;
const MAX_QUOTE_AGE_MS = 3 * 60 * 1000;
const time = value => typeof value === 'string' ? Date.parse(value) : NaN;
const canonical = n => n > 0 ? '+' + n : String(n);

export function americanOdds(value) {
  if (typeof value === 'string') {
    value = value.trim().replace(/−/g, '-');
    if (/^(even|evens)$/i.test(value)) return 100;
    if (!/^[+-]?\d+$/.test(value)) return null;
    value = Number(value);
  }
  return Number.isSafeInteger(value) && Math.abs(value) >= 100 && Math.abs(value) <= 100000 ? value : null;
}

// Parse the same pregame ESPN scoreboard feed already in use. Keep a single
// named bookmaker's two-sided quote; never infer odds from a spread or model.
export function extractPregameMoneyline(event, observedAt) {
  const c = event?.competitions?.[0];
  const state = c?.status?.type?.state ?? event?.status?.type?.state;
  const kickoff = event?.date ?? c?.date;
  if (state !== 'pre' || !(time(observedAt) < time(kickoff))) return null;
  for (const q of Array.isArray(c?.odds) ? c.odds : []) {
    const book = q?.provider?.name;
    if (typeof book !== 'string' || !book.trim()) continue;
    let home = americanOdds(q?.moneyline?.home?.close?.odds);
    let away = americanOdds(q?.moneyline?.away?.close?.odds);
    if (home === null || away === null) {
      home = americanOdds(q?.homeTeamOdds?.moneyLine);
      away = americanOdds(q?.awayTeamOdds?.moneyLine);
    }
    if (home === null || away === null) continue;
    return {source:'ESPN scoreboard',book:book.trim(),gameId:String(event.id),
      observedAt,kickoff,home,away};
  }
  return null;
}

export function freezeOddsShadow(quote, ticket, pick) {
  const prediction = {
    recordedAt: pick?.recorded ?? null,
    model: pick?.model ?? null,
    probabilityHome: Number.isFinite(pick?.probability) ? pick.probability : null,
    baselineProbabilityHome: Number.isFinite(pick?.baseline_probability) ? pick.baseline_probability : null,
    qualifiedSignals: Array.isArray(pick?.qualified_signals) ? [...pick.qualified_signals].sort() : [],
    shadowWeight: Number.isFinite(pick?.shadow_weight) ? pick.shadow_weight : null,
    modelVersion: typeof pick?.model_version === 'string' ? pick.model_version : null
  };
  // Preserve the pregame weighted-model attribution without touching settlement.
  if(pick?.weighted_signals && typeof pick.weighted_signals==='object' && !Array.isArray(pick.weighted_signals)){
    prediction.weightedSignals=Object.fromEntries(Object.entries(pick.weighted_signals)
      .filter(([,v])=>[1,2,3].includes(v?.weight)&&Number.isFinite(v?.delta))
      .sort(([a],[b])=>a.localeCompare(b))
      .map(([k,v])=>[k,{weight:v.weight,delta:v.delta,qualified:v.qualified===true}]));
  }
  prediction.fingerprint = createHash('sha256').update(JSON.stringify({...prediction, side:ticket.side, gameId:ticket.gameId})).digest('hex');
  const base = {schemaVersion:SCHEMA,placementAt:ticket.placedAt,prediction};
  const placed = time(ticket.placedAt), kickoff = time(ticket.kickoff), observed = time(quote?.observedAt);
  const reason = !quote ? 'no-pregame-quote' :
    String(quote.gameId) !== String(ticket.gameId) || time(quote.kickoff) !== kickoff ? 'game-mismatch' :
    !Number.isFinite(placed) || !Number.isFinite(kickoff) || !Number.isFinite(observed) ||
      observed > placed || observed >= kickoff || placed >= kickoff ? 'invalid-timestamp' :
    placed-observed > MAX_QUOTE_AGE_MS ? 'stale-quote' :
    !['home','away'].includes(ticket.side) || americanOdds(quote.home) === null ||
      americanOdds(quote.away) === null || typeof quote.book !== 'string' || !quote.book.trim() ? 'invalid-quote' : null;
  if (reason) return {...base,status:'unavailable',reason};
  return {...base,status:'quoted',source:quote.source,book:quote.book,observedAt:quote.observedAt,
    home:americanOdds(quote.home),away:americanOdds(quote.away),
    selectedOdds:americanOdds(quote[ticket.side])};
}

// Settle in cents to avoid cumulative floating-point drift.
export function settleMoneylineCents(units, odds, result) {
  const line = americanOdds(odds);
  if (!Number.isFinite(units) || units<=0 || line===null) return null;
  if (result==='loss') return -Math.round(units*100);
  if (result==='push') return 0;
  if (result!=='win') return null;
  return Math.round(units*100*(line>0 ? line/100 : 100/Math.abs(line)));
}

// A paired cohort: compare only tickets whose original quote was frozen.
// Old/imported/cancelled tickets cannot silently enter the odds experiment.
export function summarizeOddsShadow(rows) {
  const totals = {tracked:0,quoted:0,unavailable:0,settled:0,pending:0,wins:0,losses:0,pushes:0,
    stakeCents:0,fixedNetCents:0,oddsNetCents:0,roi:null,history:[]};
  for (const bet of rows) {
    const s=bet.oddsShadow;
    if (bet.source!=='nba-auto-pick'||bet.imported||bet.canceledAt||s?.schemaVersion!==SCHEMA) continue;
    totals.tracked++;
    if (s.status!=='quoted'||americanOdds(s.selectedOdds)===null) {
      totals.unavailable++; continue;
    }
    totals.quoted++;
    const net=settleMoneylineCents(bet.units,s.selectedOdds,bet.result);
    if (net===null) totals.pending++;
    else {
      totals.settled++;
      totals.stakeCents+=Math.round(bet.units*100);
      totals.fixedNetCents+=bet.result==='win'?Math.round(bet.units*100):bet.result==='loss'?-Math.round(bet.units*100):0;
      totals.oddsNetCents+=net;
      if(bet.result==='win')totals.wins++;
      if(bet.result==='loss')totals.losses++;
      if(bet.result==='push')totals.pushes++;
    }
    totals.history.push({gameId:bet.gameId,date:bet.date,team:bet.pick,book:s.book,
      moneyline:canonical(s.selectedOdds),observedAt:s.observedAt,placedAt:bet.placedAt,
      predictionAt:s.prediction?.recordedAt,model:s.prediction?.model,modelFingerprint:s.prediction?.fingerprint,
      units:bet.units,result:bet.result??'pending',netCents:net});
  }
  if(totals.stakeCents) totals.roi=totals.oddsNetCents/totals.stakeCents;
  totals.history.sort((a,b)=>String(b.placedAt).localeCompare(String(a.placedAt)));
  totals.history=totals.history.slice(0,25);
  return totals;
}
