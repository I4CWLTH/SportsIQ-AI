// Reuse the production model without modifying its coefficients or on-disk archive.
import {readFileSync} from 'node:fs';
import {adaptivePick, MODEL_VERSION} from '../nba-adaptive.js';
const {game, entry, capturedAt} = JSON.parse(readFileSync(0, 'utf8'));
const archive = JSON.parse(readFileSync(new URL('../nba-pilot.json', import.meta.url), 'utf8'));
const cutoff = Date.now();
if (game.state !== 'pre' || !(Date.parse(capturedAt) <= cutoff) || !(cutoff < Date.parse(game.date)) ||
    !(Date.parse(entry.latest.at) < cutoff)) throw Error('Not a valid pregame capture');
if (!Number.isFinite(game.baselineProbability ?? game.probability)) throw Error('Missing baseline');
game.probability = game.baselineProbability ?? game.probability;
delete game.adaptive;
archive.games[String(game.id)] = entry;
adaptivePick(game, archive, cutoff);
if (game.adaptive?.version !== MODEL_VERSION) throw Error('Missing adaptive model');
process.stdout.write(JSON.stringify({
  probability: game.probability,
  baseline_probability: game.baselineProbability,
  model_version: MODEL_VERSION,
  weighted_signals: Object.fromEntries(Object.entries(game.adaptive.signals)
    .filter(([,v]) => v.used)
    .map(([k,v]) => [k,{weight:v.weight,delta:v.delta,qualified:v.qualified}])),
  signals: Object.fromEntries(Object.entries(game.adaptive.signals)
    .map(([k,v]) => [k,{available:v.available,used:v.used,weight:v.weight,delta:v.delta}])),
  shadow_weight: game.adaptive.shadow.weight
}));
