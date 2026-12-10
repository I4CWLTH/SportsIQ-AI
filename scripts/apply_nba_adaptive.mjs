import {readFileSync} from 'node:fs';
import {adaptivePick} from '../nba-adaptive.js';

const games = JSON.parse(readFileSync(0, 'utf8'));
const archive = JSON.parse(readFileSync(new URL('../nba-pilot.json', import.meta.url), 'utf8'));
if (!archive.adaptive_policy || !archive.games) throw Error('Adaptive archive unavailable');
for (const game of games) {
  if (game.state !== 'pre' || !Number.isFinite(game.probability)) continue;
  // API values can already include an older adaptive correction; restart from its original baseline.
  if (Number.isFinite(game.baselineProbability)) game.probability = game.baselineProbability;
  delete game.adaptive;
  adaptivePick(game, archive);
}
process.stdout.write(JSON.stringify(games));
