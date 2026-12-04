/**
 * Free replay's option chain, Robinhood style: calls on the left, puts on the right, the
 * strike in the middle. Each cell is that contract's last trade at the playhead and the
 * volume traded so far today. Click a cell to switch to that contract (not while a
 * position is open).
 *
 * Prices are last trades, not bid/ask: the data source has no historical option quotes.
 */
import { useMemo } from "react";

import type { ReplayOptionChain } from "@/lib/api";
import { cumulativeVolume, legAt, type ChainLegData, type LegQuote } from "@/lib/optionChain";
import { cn } from "@/lib/utils";

import type { OptionSide } from "./ContractPicker";

/** Strikes shown each side of ATM. */
const SHOWN_EACH_SIDE = 5;

function compactVol(v: number): string {
  if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(1)}M`;
  if (v >= 10_000) return `${Math.round(v / 1000)}k`;
  if (v >= 1_000) return `${(v / 1000).toFixed(1)}k`;
  return String(Math.round(v));
}

export function OptionChain({
  chain,
  loading,
  error,
  sec,
  atm,
  side,
  strike,
  locked,
  onPick,
}: {
  chain: ReplayOptionChain | undefined;
  loading: boolean;
  error: boolean;
  /** The playhead's 1-minute bar start (UTC epoch seconds); null before the first bar. */
  sec: number | null;
  atm: number | null;
  side: OptionSide;
  strike: number | null;
  /** True while a practice position is open: the contract can't change. */
  locked: boolean;
  onPick: (side: OptionSide, strike: number) => void;
}) {
  // Running volume per leg, computed once per chain (not every playhead tick).
  const cum = useMemo(() => {
    const m = new Map<string, number[]>();
    for (const row of chain?.rows ?? []) {
      m.set(row.call.contract_key, cumulativeVolume(row.call.volume));
      m.set(row.put.contract_key, cumulativeVolume(row.put.volume));
    }
    return m;
  }, [chain]);

  const rows = useMemo(() => {
    if (!chain || atm == null) return [];
    const span = SHOWN_EACH_SIDE * chain.step;
    return chain.rows
      .filter((r) => Math.abs(r.strike - atm) <= span + 1e-9)
      .sort((a, b) => b.strike - a.strike); // high strikes on top, like a price ladder
  }, [chain, atm]);

  const quote = (leg: ChainLegData): LegQuote | null =>
    sec == null ? null : legAt(leg, cum.get(leg.contract_key) ?? [], sec);

  const cell = (leg: ChainLegData, s: OptionSide, k: number) => {
    const q = quote(leg);
    const picked = side === s && strike === k;
    const itm = atm != null && (s === "call" ? k < atm : k > atm);
    return (
      <button
        type="button"
        disabled={locked || !q}
        onClick={() => onPick(s, k)}
        aria-pressed={picked}
        aria-label={`${k}${s === "call" ? "C" : "P"}${q ? ` last ${q.last.toFixed(2)}` : " no trades yet"}`}
        className={cn(
          "grid grid-cols-2 items-baseline gap-1 px-1.5 py-0.5 text-right tabular",
          itm && "bg-muted/40",
          picked && (s === "call" ? "bg-up/20 ring-1 ring-inset ring-up" : "bg-down/20 ring-1 ring-inset ring-down"),
          !locked && q && "hover:bg-muted",
          "disabled:cursor-default",
        )}
      >
        <span className={cn("font-mono", q?.stale && "text-muted-foreground")}>
          {q ? q.last.toFixed(2) : "–"}
        </span>
        <span className="font-mono text-muted-foreground">{q ? compactVol(q.volume) : ""}</span>
      </button>
    );
  };

  return (
    <section className="border-t border-border" aria-label="Option chain" data-testid="option-chain">
      <div className="flex items-baseline justify-between px-3 pt-2">
        <div className="label-caps text-label font-semibold text-muted-foreground">Option chain</div>
        <div className="text-label text-muted-foreground">
          {locked ? "Locked while in a trade" : "Last · Vol"}
        </div>
      </div>
      {error ? (
        <p className="px-3 py-2 text-label text-muted-foreground">The chain could not be loaded.</p>
      ) : !chain && loading ? (
        <p className="px-3 py-2 text-label text-muted-foreground">Loading the chain…</p>
      ) : rows.length === 0 ? (
        <p className="px-3 py-2 text-label text-muted-foreground">The chain shows once the day has a bar.</p>
      ) : (
        <div className="num px-1 pb-2 pt-1 text-label">
          <div className="grid grid-cols-[1fr_auto_1fr] px-0.5 pb-0.5 text-muted-foreground">
            <span className="pl-1.5 text-up">Calls</span>
            <span className="w-14 text-center">Strike</span>
            <span className="pr-1.5 text-right text-down">Puts</span>
          </div>
          {rows.map((r) => {
            const isAtm = atm != null && r.strike === atm;
            return (
              <div
                key={r.strike}
                className={cn(
                  "grid grid-cols-[1fr_auto_1fr] items-stretch",
                  isAtm && "border-y border-primary/40",
                )}
              >
                {cell(r.call, "call", r.strike)}
                <span
                  className={cn(
                    "w-14 self-center text-center font-mono",
                    isAtm ? "font-semibold text-foreground" : "text-muted-foreground",
                  )}
                  title={isAtm ? "At the money" : undefined}
                >
                  {r.strike}
                </span>
                {cell(r.put, "put", r.strike)}
              </div>
            );
          })}
          <p className="px-1.5 pt-1 text-[10px] leading-tight text-muted-foreground">
            Last trade, not bid/ask (no historical option quotes). Grey price = no trade this minute.
          </p>
        </div>
      )}
    </section>
  );
}
