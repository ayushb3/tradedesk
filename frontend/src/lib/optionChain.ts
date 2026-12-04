/**
 * Free replay's option chain: pure helpers (no React). The server sends each contract's
 * whole day of 1-minute prints; everything here reads them AT the playhead, so the chain
 * never shows a price from the future.
 */

/** One side of one strike, as GET /api/replay/option-chain sends it (ts = UTC epoch seconds). */
export interface ChainLegData {
  contract_key: string;
  available: boolean;
  ts: number[];
  close: number[];
  volume: number[];
}

/** What a chain cell shows at the playhead. */
export interface LegQuote {
  /** Last traded price at or before the playhead. */
  last: number;
  /** Contracts traded so far today, up to the playhead. */
  volume: number;
  /** True when the contract did not trade in the playhead minute (last is older). */
  stale: boolean;
}

/**
 * The chain strip's middle strike: ATM snapped to a bucket of `bucket` strikes, so the
 * strip is only refetched once price moves a few strikes, not on every tick.
 */
export function chainCenter(atm: number, step: number, bucket = 4): number {
  const size = step * bucket;
  return Math.round(atm / size) * size;
}

/** The strike that follows the money: ATM plus the picked offset (in strikes). */
export function followStrike(atm: number, offset: number, step: number): number {
  return atm + offset * step;
}

/** How many strikes `strike` sits from ATM (positive = above). */
export function offsetFor(strike: number, atm: number, step: number): number {
  return Math.round((strike - atm) / step);
}

/** Running volume per bar, so a playhead lookup is one binary search. */
export function cumulativeVolume(volume: number[]): number[] {
  const out = new Array<number>(volume.length);
  let sum = 0;
  for (let i = 0; i < volume.length; i++) {
    sum += volume[i];
    out[i] = sum;
  }
  return out;
}

/**
 * The leg at `sec` (UTC epoch seconds of the playhead bar's start, 1-minute scale): the
 * last print at or before it. null when it has not traded yet today.
 */
export function legAt(leg: ChainLegData, cumVol: number[], sec: number): LegQuote | null {
  const ts = leg.ts;
  let lo = 0;
  let hi = ts.length - 1;
  let found = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    if (ts[mid] <= sec) {
      found = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  if (found < 0) return null;
  return { last: leg.close[found], volume: cumVol[found], stale: ts[found] !== sec };
}

/**
 * The 1-minute bar that matches the chart's playhead bar. On a coarser chart (5m, 15m)
 * the playhead bar closes at its LAST minute, so read the chain there; seconds mode
 * passes its already-cut minute through (barSec 60).
 */
export function chainSec(playBarStart: number, barSec: number): number {
  return barSec > 60 ? playBarStart + barSec - 60 : playBarStart;
}
