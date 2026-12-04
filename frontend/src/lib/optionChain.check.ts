/** Self-check for optionChain.ts (synthetic numbers only). Run: npm run check:sim */
import {
  chainCenter,
  chainSec,
  cumulativeVolume,
  followStrike,
  legAt,
  offsetFor,
  type ChainLegData,
} from "./optionChain";

let failures = 0;
function eq(name: string, got: unknown, want: unknown) {
  if (JSON.stringify(got) !== JSON.stringify(want)) {
    failures++;
    console.error(`FAIL ${name}: got ${JSON.stringify(got)} want ${JSON.stringify(want)}`);
  } else console.log(`ok   ${name}`);
}

eq("center SPY snaps to 4", chainCenter(601, 1), 600);
eq("center SPY up", chainCenter(603, 1), 604);
eq("center SPXW snaps to 20", chainCenter(7585, 5), 7580);
eq("follow +2", followStrike(600, 2, 1), 602);
eq("follow SPXW -1", followStrike(7575, -1, 5), 7570);
eq("offset", offsetFor(603, 600, 1), 3);
eq("offset SPXW", offsetFor(7565, 7575, 5), -2);

const leg: ChainLegData = {
  contract_key: "SPY_261013_C_600",
  available: true,
  ts: [100, 160, 280],
  close: [1.0, 1.2, 0.9],
  volume: [10, 5, 7],
};
const cum = cumulativeVolume(leg.volume);
eq("cum volume", cum, [10, 15, 22]);
eq("before first print", legAt(leg, cum, 99), null);
eq("exact minute", legAt(leg, cum, 160), { last: 1.2, volume: 15, stale: false });
eq("no print this minute -> last, stale", legAt(leg, cum, 220), { last: 1.2, volume: 15, stale: true });
eq("never past the playhead", legAt(leg, cum, 279)?.last, 1.2);
eq("after last", legAt(leg, cum, 9999), { last: 0.9, volume: 22, stale: true });
eq("empty leg", legAt({ ...leg, ts: [], close: [], volume: [] }, [], 500), null);

eq("chainSec 1m", chainSec(1000, 60), 1000);
eq("chainSec 5m reads the last minute", chainSec(1000, 300), 1240);

if (failures) {
  console.error(`${failures} failure(s)`);
  process.exit(1);
}
