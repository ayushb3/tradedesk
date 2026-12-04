"""Replay session endpoint (M2).

Contract seam (quant owns the implementation):
    app.indicators.service.compute_replay_session(
        provider, symbol: str, session_date: date, settings
    ) -> ReplaySessionResponse

The returned arrays (indicators + levels) MUST be causal and aligned index-for-
index with candles: value at i uses only candles[0..i]. See models/replay.py.
"""
from __future__ import annotations

import logging
import re
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.deps import provider_dep, settings_dep
from app.config import Settings
from app.desk import caller_levels
from app.models.replay import (
    DaySoFarResponse,
    RealResult,
    ReplayFill,
    ReplayContractResponse,
    ReplayDayFill,
    ReplayDayFillsResponse,
    ReplayDayResponse,
    ReplayDayTrade,
    ReplayFillsResponse,
    ReplayNeighbors,
    ChainLeg,
    ChainRow,
    ReplayOptionBarsResponse,
    ReplayOptionChainResponse,
    ReplaySecondsResponse,
    ReplaySecondsWindowResponse,
    ReplaySessionResponse,
    ReplayTradeResponse,
    StockQuoteResponse,
)
from app.models.market import OptionContract
from app.providers.base import DataProvider

router = APIRouter(tags=["replay"])

# Timeframes the providers can serve (see webull provider _TIMEFRAME_TO_WEBULL
# and the mock provider, which resamples from 1m). Keep in sync with those.
_SUPPORTED_TIMEFRAMES = {"1m", "5m", "15m", "1h", "1d"}

# Guardrails on indicator params so a crafted request can't ask for absurd work.
_MAX_EMA_PERIODS = 6
_MIN_PERIOD = 1
_MAX_PERIOD = 500


def _parse_ema_periods(raw: str | None) -> tuple[int, ...]:
    """Parse a comma-separated EMA-periods string, e.g. "9,21,50,200".

    Falls back to the service default when unset/blank. Raises HTTP 400 on
    malformed or out-of-range values.
    """
    if raw is None or raw.strip() == "":
        from app.indicators.service import DEFAULT_EMA_PERIODS

        return DEFAULT_EMA_PERIODS
    periods: list[int] = []
    for tok in raw.split(","):
        tok = tok.strip()
        if not tok:
            continue
        try:
            p = int(tok)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"invalid ema period: {tok!r}")
        if not (_MIN_PERIOD <= p <= _MAX_PERIOD):
            raise HTTPException(
                status_code=400,
                detail=f"ema period {p} out of range [{_MIN_PERIOD}, {_MAX_PERIOD}]",
            )
        periods.append(p)
    if not periods:
        raise HTTPException(status_code=400, detail="ema_periods must list at least one period")
    if len(periods) > _MAX_EMA_PERIODS:
        raise HTTPException(
            status_code=400,
            detail=f"at most {_MAX_EMA_PERIODS} ema periods allowed",
        )
    return tuple(periods)


@router.get("/replay/session", response_model=ReplaySessionResponse)
def replay_session(
    symbol: str = Query(...),
    date_: date = Query(..., alias="date"),
    timeframe: str = Query("1m"),
    ema_periods: str | None = Query(None, description="Comma-separated, e.g. 9,21,50,200"),
    rsi_period: int = Query(14, ge=_MIN_PERIOD, le=_MAX_PERIOD),
    or_minutes: int | None = Query(None, ge=1, le=390),
    provider: DataProvider = Depends(provider_dep),
    settings: Settings = Depends(settings_dep),
) -> ReplaySessionResponse:
    if timeframe not in _SUPPORTED_TIMEFRAMES:
        raise HTTPException(
            status_code=400,
            detail=f"unsupported timeframe {timeframe!r}; "
            f"expected one of {sorted(_SUPPORTED_TIMEFRAMES)}",
        )
    periods = _parse_ema_periods(ema_periods)

    try:
        from app.indicators.service import compute_replay_session
    except ImportError:
        raise HTTPException(status_code=501, detail="indicators service not implemented")
    try:
        session = compute_replay_session(
            provider,
            symbol.upper(),
            date_,
            settings,
            timeframe=timeframe,
            ema_periods=periods,
            rsi_period=rsi_period,
            or_minutes=or_minutes,
        )
        session.caller_levels = caller_levels.load(symbol, date_)
        return session
    except NotImplementedError:
        raise HTTPException(status_code=501, detail="indicators service not implemented")


# --------------------------------------------------------------------------- #
# Replay my trade
# --------------------------------------------------------------------------- #
_DEFAULT_LEAD_MINUTES = 15
_MAX_LEAD_MINUTES = 240
_PT = ZoneInfo("America/Los_Angeles")


def _as_utc(ts: datetime) -> datetime:
    return ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts.astimezone(timezone.utc)


_AFTER_EXIT_MINUTES = 30


def _window_end(trade, head: datetime) -> datetime | None:
    """Real right edge of the x-range (exit + 30 min), revealed only once the
    playhead is at or past the exit. Before that it is None: the exit time must
    never be derivable from anything sent early. The client starts from a fixed
    window that depends only on the entry and extends when this arrives."""
    if trade.close_ts is None or _as_utc(head) < _as_utc(trade.close_ts):
        return None
    return _as_utc(trade.close_ts) + timedelta(minutes=_AFTER_EXIT_MINUTES)


def _real_result(trade, head: datetime) -> RealResult | None:
    """The real trade's net P&L and R (the ledger's one definition), on the SAME
    gate as ``window_end_ts``: None until the playhead is at or past the exit."""
    if _window_end(trade, head) is None or trade.net_pnl is None:
        return None
    return RealResult(net_pnl=trade.net_pnl, r=trade.r_multiple, r_basis=trade.r_basis)


def _load_trade_or_404(trade_id: int):
    from app.ingest.query import get_trade

    trade = get_trade(trade_id)
    if trade is None:
        raise HTTPException(status_code=404, detail="trade not found")
    return trade


def revealed_fills(trade_id: int, playhead: datetime) -> list[ReplayFill]:
    """Server-side gate: only fills with ts <= playhead are ever returned."""
    from app.ingest.query import get_trade_fills

    # Whole seconds: the playhead means "this second has printed", so a fill that printed
    # anywhere inside second S shows at playhead S (the same rule as the second bars).
    head = _as_utc(playhead).replace(microsecond=0)
    out: list[ReplayFill] = []
    for f in get_trade_fills(trade_id):
        if _as_utc(f.ts).replace(microsecond=0) <= head:
            out.append(
                ReplayFill(
                    seq=f.seq,
                    role=f.role,
                    side=f.side,
                    qty=f.qty,
                    price=f.price,
                    ts=f.ts,
                    time_pt=_as_utc(f.ts).astimezone(_PT).strftime("%H:%M:%S PT"),
                    order_type=f.order_type,
                    value=round(f.qty * f.price * f.multiplier, 2),
                )
            )
    return out


@router.get("/replay/trade/{trade_id}", response_model=ReplayTradeResponse)
def replay_trade(
    trade_id: int,
    lead_minutes: int = Query(_DEFAULT_LEAD_MINUTES, ge=0, le=_MAX_LEAD_MINUTES),
    playhead: datetime | None = Query(
        None, description="Reveal fills at or before this time. Default: the start."
    ),
    timeframe: str = Query("1m"),
    provider: DataProvider = Depends(provider_dep),
    settings: Settings = Depends(settings_dep),
) -> ReplayTradeResponse:
    if timeframe not in _SUPPORTED_TIMEFRAMES:
        raise HTTPException(status_code=400, detail=f"unsupported timeframe {timeframe!r}")
    trade = _load_trade_or_404(trade_id)
    start_ts = _as_utc(trade.open_ts) - timedelta(minutes=lead_minutes)
    head = _as_utc(playhead) if playhead is not None else start_ts

    from app.indicators.service import compute_replay_session

    session = compute_replay_session(
        provider, trade.symbol.upper(), trade.session_date, settings, timeframe=timeframe
    )
    session.caller_levels = caller_levels.load(trade.symbol, trade.session_date)
    start_index = next(
        (i for i, c in enumerate(session.candles) if _as_utc(c.ts) >= start_ts),
        max(len(session.candles) - 1, 0),
    )
    return ReplayTradeResponse(
        trade_id=trade_id,
        symbol=session.symbol,
        lead_minutes=lead_minutes,
        start_ts=start_ts,
        start_index=start_index,
        window_end_ts=_window_end(trade, head),
        real_result=_real_result(trade, head),
        playhead=head,
        session=session,
        fills=revealed_fills(trade_id, head),
    )


@router.get("/replay/trade/{trade_id}/fills", response_model=ReplayFillsResponse)
def replay_trade_fills(
    trade_id: int,
    playhead: datetime = Query(..., description="Reveal fills at or before this time."),
) -> ReplayFillsResponse:
    """Light poll for the UI as the playhead moves (no candles re-sent)."""
    trade = _load_trade_or_404(trade_id)
    head = _as_utc(playhead)
    return ReplayFillsResponse(
        trade_id=trade_id,
        playhead=head,
        fills=revealed_fills(trade_id, head),
        window_end_ts=_window_end(trade, head),
        real_result=_real_result(trade, head),
    )


@router.get("/replay/trade/{trade_id}/contract", response_model=ReplayContractResponse)
def replay_trade_contract(
    trade_id: int,
    lead_minutes: int = Query(_DEFAULT_LEAD_MINUTES, ge=0, le=_MAX_LEAD_MINUTES),
    playhead: datetime | None = Query(
        None, description="Reveal fills at or before this time. Default: the start."
    ),
    provider: DataProvider = Depends(provider_dep),
) -> ReplayContractResponse:
    """Contract mode: the trade's own option premium 1-min bars, plus the stop
    line (same `stop_price` and ledger risk as the trade review). Fills keep the
    server-side playhead gate. When premium bars are unavailable the response
    has `available=false` and no bars, stop or fills."""
    from app.analytics.excursions import stop_price
    from app.desk.rules import load_rules
    from app.ingest.trade_excursions import UNAVAILABLE, fetch_bars, locate_position

    trade = _load_trade_or_404(trade_id)
    start_ts = _as_utc(trade.open_ts) - timedelta(minutes=lead_minutes)
    head = _as_utc(playhead) if playhead is not None else start_ts
    base = dict(
        trade_id=trade_id, lead_minutes=lead_minutes, start_ts=start_ts, playhead=head,
        session_date=trade.session_date, window_end_ts=_window_end(trade, head),
        real_result=_real_result(trade, head),
    )

    bars, contract, reason = fetch_bars(trade_id, provider)
    if bars is None or not bars.bars:
        return ReplayContractResponse(
            available=False,
            reason=reason if contract is None else UNAVAILABLE,
            symbol=contract.descriptor if contract is not None else None,
            **base,
        )

    stop = None
    stop_assumed = False
    try:
        found = locate_position(trade_id, load_rules())
    except ValueError:  # unreadable rules file: replay still works, without a stop line
        found = None
    if found is not None:
        _, _, a = found
        if a.avg_in is not None:
            stop = stop_price(a.avg_in, a.qty_in, a.risk)
            stop_assumed = a.written_max_loss is None

    candles = bars.bars
    start_index = next(
        (i for i, c in enumerate(candles) if _as_utc(c.ts) >= start_ts),
        max(len(candles) - 1, 0),
    )
    return ReplayContractResponse(
        available=True,
        symbol=contract.descriptor,
        start_index=start_index,
        candles=candles,
        stop_price=stop,
        stop_assumed=stop_assumed,
        synthetic=bars.synthetic,
        estimated=bars.synthetic,
        method=bars.method,
        fills=revealed_fills(trade_id, head),
        **base,
    )


# --------------------------------------------------------------------------- #
# Free replay: any 0DTE contract's premium bars
# --------------------------------------------------------------------------- #
_OPTION_ROOTS = {"SPY": 0.5, "QQQ": 0.5, "SPXW": 5.0}  # root -> strike multiple


@router.get("/replay/option-bars", response_model=ReplayOptionBarsResponse)
def replay_option_bars(
    underlying: str = Query(..., description="SPY, QQQ or SPXW"),
    type_: str = Query(..., alias="type", description="call or put"),
    strike: float = Query(...),
    date_: date = Query(..., alias="date", description="Session date; also the 0DTE expiry."),
    timeframe: str = Query("1m"),
    provider: DataProvider = Depends(provider_dep),
) -> ReplayOptionBarsResponse:
    """One 0DTE contract's real premium bars for the whole day (expiry = `date`).

    The full series is sent, like `/replay/trade/{id}/contract`: the client gates
    it to its playhead. Provider bars only, with no Black-Scholes fallback (there
    are no fills to anchor one). Provider failures or an empty day answer
    `available=false` with a reason, never a 500."""
    root = underlying.strip().upper()
    if root not in _OPTION_ROOTS:
        raise HTTPException(
            status_code=400,
            detail=f"unsupported underlying {underlying!r}; expected one of {sorted(_OPTION_ROOTS)}",
        )
    kind = type_.strip().lower()
    if kind not in ("call", "put"):
        raise HTTPException(status_code=400, detail="type must be 'call' or 'put'")
    step = _OPTION_ROOTS[root]
    if not (strike > 0) or strike == float("inf") or (strike / step) != round(strike / step):
        raise HTTPException(
            status_code=400,
            detail=f"strike must be positive and a multiple of {step:g} for {root}",
        )
    if timeframe not in _SUPPORTED_TIMEFRAMES:
        raise HTTPException(
            status_code=400,
            detail=f"unsupported timeframe {timeframe!r}; "
            f"expected one of {sorted(_SUPPORTED_TIMEFRAMES)}",
        )

    contract = OptionContract(
        underlying=root, option_type=kind.upper(), strike=strike, expiry=date_.isoformat()
    )
    base = dict(
        symbol=contract.descriptor, contract_key=contract.contract_key, underlying=root,
        option_type=kind, strike=strike, expiry=date_,
    )
    try:
        bars = provider.get_option_bars(contract, date_, timeframe)
    except Exception:  # a provider outage must not 500 the picker
        return ReplayOptionBarsResponse(
            available=False, reason="option bars could not be loaded", **base
        )
    if not bars:
        return ReplayOptionBarsResponse(
            available=False, reason="no option prints for this contract on that day", **base
        )
    return ReplayOptionBarsResponse(available=True, candles=list(bars), **base)


# The chain's strike spacing (what the picker steps by), not the finest listed strike.
_log = logging.getLogger(__name__)

_CHAIN_STEPS = {"SPY": 1.0, "QQQ": 1.0, "SPXW": 5.0}
_CHAIN_MAX_WIDTH = 10
# Contracts fetched at once on a cold chain (provider round trips; cached days are local).
_CHAIN_WORKERS = 6


def _epoch_utc(ts: datetime) -> int:
    """Epoch seconds; a naive time (cached bars are stored naive) is UTC, never local."""
    return int((ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)).timestamp())


def _chain_leg(
    provider: DataProvider, contract: OptionContract, day: date, *, quiet: bool = True
) -> ChainLeg | None:
    """One contract's leg. With ``quiet`` a provider error answers None (retry later);
    otherwise it is logged and the leg comes back unavailable."""
    try:
        bars = provider.get_option_bars(contract, day, "1m") or []
    except Exception:  # one bad contract must not sink the whole chain
        if quiet:
            return None
        _log.warning("option chain: %s failed after a retry", contract.contract_key, exc_info=True)
        bars = []
    bars = sorted(bars, key=lambda c: c.ts)
    return ChainLeg(
        contract_key=contract.contract_key,
        available=bool(bars),
        ts=[_epoch_utc(c.ts) for c in bars],
        close=[float(c.close) for c in bars],
        volume=[float(c.volume or 0) for c in bars],
    )


@router.get("/replay/option-chain", response_model=ReplayOptionChainResponse)
def replay_option_chain(
    underlying: str = Query(..., description="SPY, QQQ or SPXW"),
    center: float = Query(..., description="Middle strike; a multiple of the chain step."),
    date_: date = Query(..., alias="date", description="Session date; also the 0DTE expiry."),
    width: int = Query(6, ge=1, le=_CHAIN_MAX_WIDTH, description="Strikes each side of center."),
    provider: DataProvider = Depends(provider_dep),
) -> ReplayOptionChainResponse:
    """A 0DTE chain strip: `center` +/- `width` strikes, a call and a put at each, with
    every contract's real 1-minute prints for the whole day (expiry = `date`).

    Like `/replay/option-bars`, the full day is sent and the client gates it to its
    playhead. Provider prints only, no model prices. Contracts with no prints (or a
    provider error) come back `available=false`; the endpoint itself never 500s on one."""
    root = underlying.strip().upper()
    if root not in _CHAIN_STEPS:
        raise HTTPException(
            status_code=400,
            detail=f"unsupported underlying {underlying!r}; expected one of {sorted(_CHAIN_STEPS)}",
        )
    step = _CHAIN_STEPS[root]
    if not (center > 0) or center == float("inf") or (center / step) != round(center / step):
        raise HTTPException(
            status_code=400,
            detail=f"center must be positive and a multiple of {step:g} for {root}",
        )
    strikes = [center + i * step for i in range(-width, width + 1)]
    strikes = [k for k in strikes if k > 0]
    contracts = [
        OptionContract(underlying=root, option_type=kind, strike=k, expiry=date_.isoformat())
        for k in strikes
        for kind in ("CALL", "PUT")
    ]
    # The first fetch runs alone so a lazily built HTTP client is set up once, then the
    # rest share it.
    first = [_chain_leg(provider, contracts[0], date_)]
    with ThreadPoolExecutor(max_workers=_CHAIN_WORKERS) as pool:
        tried = first + list(pool.map(lambda c: _chain_leg(provider, c, date_), contracts[1:]))
    # A contract that errored (rate limit, a busy cache write) gets one more try, alone.
    legs = [
        leg if leg is not None else _chain_leg(provider, c, date_, quiet=False)
        for c, leg in zip(contracts, tried)
    ]
    rows = [
        ChainRow(strike=k, call=legs[2 * i], put=legs[2 * i + 1]) for i, k in enumerate(strikes)
    ]
    return ReplayOptionChainResponse(
        underlying=root, expiry=date_, center=center, step=step, rows=rows
    )


@router.get("/replay/trade/{trade_id}/seconds", response_model=ReplaySecondsResponse)
def replay_trade_seconds(
    trade_id: int,
    playhead: datetime = Query(..., description="Reveal second bars up to and including this second."),
    res: str = Query("1s", description="Bar resolution: 1s or 5s."),
    after: datetime | None = Query(
        None, description="Incremental fetch: only bars newer than this timestamp."
    ),
    lead_minutes: int = Query(_DEFAULT_LEAD_MINUTES, ge=0, le=_MAX_LEAD_MINUTES),
    provider: DataProvider = Depends(provider_dep),
) -> ReplaySecondsResponse:
    """Seconds mode: tick-trade bars for the contract and its underlying, cut at the
    playhead on the SERVER (like fills). The playhead is a whole second and means
    "this second has printed": a bar is sent only once its last second is at or
    before it, so a 5s bar waits for its fifth second. The client polls with `after`
    and never holds a bar from the future. Unavailable sources answer
    `available=false` with a reason (mock data, no prints, a 403 on the free plan)."""
    from app.ingest.second_bars import get_trade_seconds
    from app.providers.seconds import parse_res, rebucket, revealed

    try:
        res_s = parse_res(res)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    head = _as_utc(playhead).replace(microsecond=0)
    floor_after = _as_utc(after) if after is not None else None
    base = dict(trade_id=trade_id, res=res, playhead=head, after=floor_after)

    found = get_trade_seconds(trade_id, provider, lead_minutes)
    if found is None:
        raise HTTPException(status_code=404, detail="trade not found")
    if not found.available:
        return ReplaySecondsResponse(
            available=False, reason=found.reason, start_ts=found.start, **base
        )

    def cut(bars):
        if res_s != 1:
            bars = rebucket(bars, res_s)
        out = revealed(bars, head, res_s)
        if floor_after is not None:
            out = [b for b in out if _as_utc(b.ts) > floor_after]
        return out

    return ReplaySecondsResponse(
        available=True, start_ts=found.start, contract=cut(found.contract),
        underlying=cut(found.underlying), contract_label=found.contract_label,
        underlying_symbol=found.underlying_symbol, source_label=found.source_label, **base,
    )


_SECONDS_SYMBOL = re.compile(r"^[A-Z.]{1,10}$")
_MAX_SECONDS_WINDOW = timedelta(minutes=30)
# Closed windows never change, so their 1s bars are kept (server-side, bounded).
_SECONDS_CACHE_MAX = 32
_seconds_cache: "OrderedDict[tuple, tuple[str | None, list]]" = OrderedDict()
_seconds_lock = threading.Lock()  # routes run in a threadpool


def clear_seconds_cache() -> None:
    _seconds_cache.clear()


@router.get("/replay/seconds", response_model=ReplaySecondsWindowResponse)
def replay_seconds_window(
    symbol: str = Query(..., description="Ticker, e.g. SPY. Index roots (SPX/SPXW) serve SPY, labelled."),
    start: datetime = Query(..., description="Window start (ISO 8601)."),
    end: datetime = Query(..., description="Window end (ISO 8601); at most 30 minutes after start."),
    res: str = Query("1s", description="Bar resolution: 1s, 5s, 15s or 30s."),
    playhead: datetime | None = Query(
        None, description="Reveal only bars whose last second is at or before this second."
    ),
    provider: DataProvider = Depends(provider_dep),
) -> ReplaySecondsWindowResponse:
    """Tick-trade second bars (real volume) for any symbol over a short window. Provider
    failures, missing prints and empty windows answer `available=false` with a reason;
    bars are never synthesized."""
    from app.providers.alpaca.symbols import INDEX_PROXY, PROXY_LABEL
    from app.providers.seconds import parse_res, rebucket, revealed

    sym = symbol.strip().upper()
    if not _SECONDS_SYMBOL.match(sym):
        raise HTTPException(status_code=400, detail="symbol must be letters and dots only")
    try:
        res_s = parse_res(res)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    s, e = _as_utc(start).replace(microsecond=0), _as_utc(end).replace(microsecond=0)
    if e <= s:
        raise HTTPException(status_code=400, detail="end must be after start")
    if e - s > _MAX_SECONDS_WINDOW:
        raise HTTPException(status_code=400, detail="window must be at most 30 minutes")
    head = _as_utc(playhead).replace(microsecond=0) if playhead is not None else None
    base = dict(symbol=sym, res=res, start=s, end=e, playhead=head)

    fetch_sym = INDEX_PROXY.get(sym, sym)
    label = PROXY_LABEL if sym in INDEX_PROXY else None
    base["source_label"] = label

    key = (fetch_sym, s, e)
    with _seconds_lock:
        cached = _seconds_cache.get(key)
        if cached is not None:
            _seconds_cache.move_to_end(key)
    if cached is not None:
        bars = cached
    else:
        from app.providers.seconds import SecondsUnavailable

        if not hasattr(provider, "get_second_bars"):
            return ReplaySecondsWindowResponse(
                available=False, reason="this data source has no trade prints", **base
            )
        try:
            bars = list(provider.get_second_bars(fetch_sym, s, e))
        except SecondsUnavailable as exc:
            return ReplaySecondsWindowResponse(available=False, reason=str(exc), **base)
        except Exception:  # a provider outage must not 500 the replay
            return ReplaySecondsWindowResponse(
                available=False, reason="second bars could not be loaded", **base
            )
        if bars and e < datetime.now(timezone.utc) - timedelta(minutes=20):
            with _seconds_lock:
                _seconds_cache[key] = bars
                while len(_seconds_cache) > _SECONDS_CACHE_MAX:
                    _seconds_cache.popitem(last=False)
    if not bars:
        return ReplaySecondsWindowResponse(
            available=False, reason="no trade prints in this window", **base
        )

    out = rebucket(bars, res_s) if res_s != 1 else list(bars)
    if head is not None:
        out = revealed(out, head, res_s)
    return ReplaySecondsWindowResponse(available=True, candles=out, **base)


@router.get("/replay/trade/{trade_id}/day-so-far", response_model=DaySoFarResponse)
def replay_day_so_far(trade_id: int) -> DaySoFarResponse:
    """Rule-bar state for the replayed trade, filtered on the server so later
    trades never reach the browser. Counts only positions whose last fill is
    strictly before this trade's entry; this trade is never counted. Carries no
    end-of-day flag and no final day net."""
    from app.desk import days as desk_days
    from app.desk.rules import is_after_window, load_rules

    trade = _load_trade_or_404(trade_id)
    base = dict(trade_id=trade_id, session_date=trade.session_date)
    try:
        rules = load_rules()
    except ValueError:  # unreadable rules file: the bar shows dashes
        return DaySoFarResponse(**base)

    entry = _as_utc(trade.open_ts)
    d = desk_days.get_day(trade.session_date, rules)
    net = 0.0
    prior = 0
    own_source = None
    plan_caller = None
    if d is not None:
        for lp, a in zip(d.loaded, d.result.positions):
            if lp.trade_id == trade_id:
                own_source = lp.call_source
                plan_caller = lp.plan.caller if lp.plan is not None else None
                continue
            if not a.closed or a.pnl is None or not a.fills:
                continue
            if max(_as_utc(f.ts) for f in a.fills) < entry:
                net += a.pnl
                prior += 1
    return DaySoFarResponse(
        **base,
        net_so_far=round(net, 2),
        prior_trades=prior,
        daily_stop=rules.daily_stop,
        daily_target=rules.daily_target,
        cutoff=rules.window.end,
        entry="after" if is_after_window(rules, entry, trade.session_date) else "before",
        call_source=own_source or plan_caller or None,
    )


# --------------------------------------------------------------------------- #
# Navigation: prev/next trade, and a whole day
# --------------------------------------------------------------------------- #
@router.get("/replay/trade/{trade_id}/neighbors", response_model=ReplayNeighbors)
def replay_trade_neighbors(trade_id: int) -> ReplayNeighbors:
    """The trade before and after this one: same day in time order, then the
    adjacent day. Ids only (no times, prices or results)."""
    from app.desk import replay_nav

    found = replay_nav.neighbors(trade_id)
    if found is None:
        raise HTTPException(status_code=404, detail="trade not found")
    return ReplayNeighbors(trade_id=trade_id, prev_id=found[0], next_id=found[1])


def _day_trades_or_404(day: date, symbol: str | None) -> tuple[str, list[str], list[dict]]:
    from app.desk import replay_nav

    trades = replay_nav.day_trades(day)
    if not trades:
        raise HTTPException(status_code=404, detail="no trades on that day")
    symbols = replay_nav.day_symbols(trades)
    sym = symbol.upper() if symbol else symbols[0]
    if sym not in symbols:
        raise HTTPException(status_code=404, detail=f"no {sym} trades on that day")
    return sym, symbols, [t for t in trades if t["symbol"] == sym]


@router.get("/replay/day/{day}", response_model=ReplayDayResponse)
def replay_day(
    day: date,
    symbol: str | None = Query(None, description="Underlying; default: the day's most traded."),
    provider: DataProvider = Depends(provider_dep),
    settings: Settings = Depends(settings_dep),
) -> ReplayDayResponse:
    """One session for a whole day's trades on one underlying. Trade times, fills and
    results are NOT here: they come from the playhead-gated ``/fills`` poll."""
    from app.indicators.service import compute_replay_session

    sym, symbols, trades = _day_trades_or_404(day, symbol)
    session = compute_replay_session(provider, sym, day, settings, timeframe="1m")
    session.caller_levels = caller_levels.load(sym, day)
    return ReplayDayResponse(
        session_date=day, symbol=sym, symbols=symbols, trade_count=len(trades), session=session
    )


@router.get("/replay/day/{day}/fills", response_model=ReplayDayFillsResponse)
def replay_day_fills(
    day: date,
    playhead: datetime = Query(..., description="Reveal trades and fills at or before this time."),
    symbol: str | None = Query(None),
) -> ReplayDayFillsResponse:
    """The day's trades entered and fills printed at or before the playhead, each fill
    tagged with its trade. Nothing later is serialized."""
    sym, _, trades = _day_trades_or_404(day, symbol)
    head = _as_utc(playhead).replace(microsecond=0)
    seen: list[ReplayDayTrade] = []
    fills: list[ReplayDayFill] = []
    for t in trades:
        if t["open_ts"].replace(microsecond=0) > head:
            continue
        seen.append(ReplayDayTrade(
            trade_id=t["trade_id"], contract_label=t["contract_label"], open_ts=t["open_ts"]
        ))
        for f in revealed_fills(t["trade_id"], head):
            fills.append(ReplayDayFill(
                **f.model_dump(), trade_id=t["trade_id"], contract_label=t["contract_label"]
            ))
    fills.sort(key=lambda f: _as_utc(f.ts))
    return ReplayDayFillsResponse(
        session_date=day, symbol=sym, playhead=head, trades=seen, fills=fills
    )


@router.get("/replay/quote", response_model=StockQuoteResponse)
def replay_stock_quote(
    symbol: str = Query(..., min_length=1, max_length=12),
    at: datetime = Query(..., description="Latest quote at or before this time (a replay passes its playhead)."),
    provider: DataProvider = Depends(provider_dep),
) -> StockQuoteResponse:
    """The underlying's bid/ask at a moment, for the chart legend. Looks only at or
    before `at`; a provider without a quote source answers `available=false`."""
    head = _as_utc(at).replace(microsecond=0)
    sym = symbol.upper()
    fetch = getattr(provider, "get_stock_quote", None)
    if fetch is None:
        return StockQuoteResponse(symbol=sym, at=head, available=False, reason="no quote source for this data feed")
    try:
        q = fetch(sym, head)
    except Exception:  # a flaky upstream must not break the chart; the legend falls back to last
        return StockQuoteResponse(symbol=sym, at=head, available=False, reason="quotes could not be loaded")
    if not q or q.get("bid") is None or q.get("ask") is None:
        return StockQuoteResponse(symbol=sym, at=head, available=False, reason="no quote in the lookback window")
    return StockQuoteResponse(symbol=sym, at=head, available=True, **q)
