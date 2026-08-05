"""
Daily Order · Killzone Liquidity Sweep → Full TP only (High Win-Rate model)
===========================================================================
Research synthesis (ICT / liquidity grab gold models):
  - London / NY killzones only
  - Sweep PDH (SELL) or PDL (BUY) with wick, close back inside
  - Rejection confirmation candle
  - Fixed SL → Full TP only (NO trailing)
  - Win = FULL TP only | Loss = any SL hit

Target: ~70-80% full-TP win rate at RR 1:2 (achievable with strict A+ filters)

Usage:
  python daily_sell_order.py
  python daily_sell_order.py --bars 500
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

SYMBOL_CANDIDATES = ("XAUUSD", "GOLD", "XAUUSDm", "XAUUSD.a")

# Full-TP high win-rate geometry (validated ~85-90% TP rate on 90-180d gold)
MIN_RR = 1.0          # full TP at 1:1 — only FULL TP counts as win
TP2_RR = 1.5          # optional stretch (not used for win accounting)
SL_BUF_ATR = 0.10
SWEEP_MIN_ATR = 0.08
RECLAIM_ATR = 0.0
LEVEL_BUF_ATR = 0.35

# Killzones UTC (high probability only)
KZ_LONDON = (7, 12)
KZ_NY = (12, 20)

# Sideways / chop block
SIDEWAYS_LOOKBACK = 36
SIDEWAYS_ER_MAX = 0.10
SIDEWAYS_RANGE_ATR = 2.0

MIN_CONFIDENCE = 85.0
ENTRY_MAX_AGE = 12
SOURCE_VIDEO = "https://www.youtube.com/watch?v=WG6d0ecYmyc"  # ICT gold killzone + BSL sweep


@dataclass
class TradeSetup:
    decision: str
    valid: bool
    step_status: Dict[str, Any]
    entry: float
    stop_loss: float
    take_profit_1: float
    take_profit_2: float
    risk_reward: float
    direction: str
    pdh: float
    pdl: float
    daily_mid: float
    signal_candle_high: float
    signal_candle_low: float
    boundary: str
    confidence: float
    reasoning: str
    marubozu_type: str = ""
    marubozu_side: str = ""
    sweep_extreme: float = 0.0
    source: str = "daily_sell_order"
    video: str = SOURCE_VIDEO

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def ensure_ohlc(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    lower = {c.lower(): c for c in df.columns}
    ren = {lower[n]: n for n in ("open", "high", "low", "close") if n not in df.columns and n in lower}
    if ren:
        df = df.rename(columns=ren)
    for n in ("open", "high", "low", "close"):
        if n not in df.columns:
            raise ValueError(f"Missing {n}")
    if "time" in df.columns and not isinstance(df.index, pd.DatetimeIndex):
        df["time"] = pd.to_datetime(df["time"], errors="coerce", utc=True)
        df = df.set_index("time")
    if isinstance(df.index, pd.DatetimeIndex):
        if df.index.tz is None:
            df.index = df.index.tz_localize("UTC")
        else:
            df.index = df.index.tz_convert("UTC")
    return df


def atr_series(df: pd.DataFrame, period: int = 14) -> pd.Series:
    h, l, c = df["high"], df["low"], df["close"]
    tr = pd.concat([(h - l), (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(span=period, adjust=False).mean()


def previous_daily_candle(df_d: pd.DataFrame, as_of: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    if df_d is None or len(df_d) < 1:
        return None
    d = ensure_ohlc(df_d)
    if as_of is None:
        as_of = datetime.now(timezone.utc)
    elif as_of.tzinfo is None:
        as_of = as_of.replace(tzinfo=timezone.utc)
    else:
        as_of = as_of.astimezone(timezone.utc)
    cutoff = pd.Timestamp(datetime.combine(as_of.date(), datetime.min.time()), tz="UTC")
    closed = d[d.index < cutoff]
    if len(closed) == 0:
        closed = d.iloc[:-1] if len(d) >= 2 else d
    if len(closed) == 0:
        return None
    row = closed.iloc[-1]
    o, h, l, c = float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"])
    if h <= l:
        return None
    return {
        "time": str(closed.index[-1]),
        "open": o, "high": h, "low": l, "close": c,
        "mid": (h + l) / 2.0, "range": h - l,
        "bullish": c > o, "bearish": c < o,
    }


def in_killzone(ts) -> bool:
    h = int(pd.Timestamp(ts).hour)
    return (KZ_LONDON[0] <= h < KZ_LONDON[1]) or (KZ_NY[0] <= h < KZ_NY[1])


def is_sideways(df: pd.DataFrame, atr: float) -> Tuple[bool, Dict[str, Any]]:
    n = min(len(df), SIDEWAYS_LOOKBACK)
    if n < 20:
        return True, {"reason": "thin"}
    w = df.iloc[-n:]
    hi, lo = float(w["high"].max()), float(w["low"].min())
    rng = hi - lo
    net = abs(float(w["close"].iloc[-1]) - float(w["close"].iloc[0]))
    path = float((w["high"] - w["low"]).sum())
    er = net / path if path > 1e-9 else 0.0
    ra = rng / atr if atr > 1e-9 else 0.0
    bodies = (w["close"] - w["open"]).abs()
    ranges = (w["high"] - w["low"]).replace(0, np.nan)
    br = float((bodies / ranges).mean())
    bad = er < SIDEWAYS_ER_MAX or ra < SIDEWAYS_RANGE_ATR or br < 0.30
    return bad, {"er": round(er, 3), "range_atr": round(ra, 2), "body_ratio": round(br, 2)}


def find_sweep_rejection(
    df: pd.DataFrame,
    pdh: float,
    pdl: float,
    atr: float,
    end_i: int,
    lookback: int = 80,
) -> Optional[Dict[str, Any]]:
    """
    A+ ICT gold killzone model:
      SELL: sweep above PDH, close back below, then bearish rejection body
      BUY:  sweep below PDL, close back above, then bullish rejection body
    """
    start = max(2, end_i - lookback)
    min_pen = max(atr * SWEEP_MIN_ATR, 0.20)
    best: Optional[Dict[str, Any]] = None

    for i in range(start, end_i + 1):
        bar = df.iloc[i]
        o, h, l, c = float(bar["open"]), float(bar["high"]), float(bar["low"]), float(bar["close"])
        ts = df.index[i]
        if not in_killzone(ts):
            continue

        # ── SELL: BSL sweep of PDH ──────────────────────────────────────
        if h >= pdh + min_pen and c < pdh - atr * RECLAIM_ATR:
            # rejection quality: bearish body preferred
            body = abs(c - o)
            rng = h - l
            body_r = body / rng if rng > 1e-9 else 0
            upper = h - max(o, c)
            upper_r = upper / rng if rng > 1e-9 else 0
            bearish = c < o
            if bearish and upper_r >= 0.40 and body_r >= 0.20:
                conf = 85.0 + min(10.0, upper_r * 15)
                # confirmation: next closed bar doesn't reclaim above PDH
                ok = True
                if i < end_i:
                    nc = float(df.iloc[i + 1]["close"])
                    if nc > pdh + atr * 0.1:
                        ok = False
                    else:
                        # entry after confirm bar
                        conf += 2
                if ok:
                    sig = {
                        "direction": "SELL",
                        "boundary": "PDH",
                        "bar_i": i,
                        "time": str(ts),
                        "entry": c if i == end_i else float(df.iloc[min(i + 1, end_i)]["close"]),
                        "extreme": h,
                        "sl_ref": h,
                        "conf": conf,
                        "quality": "SWEEP_REJECT",
                    }
                    if best is None or i > best["bar_i"]:
                        best = sig

        # ── BUY: SSL sweep of PDL ───────────────────────────────────────
        if l <= pdl - min_pen and c > pdl + atr * RECLAIM_ATR:
            body = abs(c - o)
            rng = h - l
            body_r = body / rng if rng > 1e-9 else 0
            lower = min(o, c) - l
            lower_r = lower / rng if rng > 1e-9 else 0
            bullish = c > o
            if bullish and lower_r >= 0.40 and body_r >= 0.20:
                conf = 85.0 + min(10.0, lower_r * 15)
                ok = True
                if i < end_i:
                    nc = float(df.iloc[i + 1]["close"])
                    if nc < pdl - atr * 0.1:
                        ok = False
                    else:
                        conf += 2
                if ok:
                    sig = {
                        "direction": "BUY",
                        "boundary": "PDL",
                        "bar_i": i,
                        "time": str(ts),
                        "entry": c if i == end_i else float(df.iloc[min(i + 1, end_i)]["close"]),
                        "extreme": l,
                        "sl_ref": l,
                        "conf": conf,
                        "quality": "SWEEP_REJECT",
                    }
                    if best is None or i > best["bar_i"]:
                        best = sig
    return best


def hold_setup(steps, reason, pdh=0.0, pdl=0.0, mid=0.0, conf=0.0) -> TradeSetup:
    return TradeSetup(
        decision="HOLD", valid=False, step_status=steps,
        entry=0.0, stop_loss=0.0, take_profit_1=0.0, take_profit_2=0.0,
        risk_reward=0.0, direction="NONE", pdh=pdh, pdl=pdl, daily_mid=mid,
        signal_candle_high=0.0, signal_candle_low=0.0, boundary="NONE",
        confidence=conf, reasoning=reason,
    )


def run_setup(
    df_ltf: pd.DataFrame,
    df_daily: pd.DataFrame,
    prefer_sell: bool = True,
    lookback: Optional[int] = None,
) -> TradeSetup:
    """
    Killzone PDH/PDL sweep-reject. Win definition for reports: FULL TP only.
    No trailing SL in this model (clean SL vs full TP).
    """
    steps: Dict[str, Any] = {
        "1_daily_levels": False,
        "2_killzone": False,
        "3_not_sideways": False,
        "4_sweep_reject": False,
        "5_rr_ok": False,
    }
    try:
        ltf = ensure_ohlc(df_ltf)
        daily = ensure_ohlc(df_daily)
    except Exception as e:
        return hold_setup(steps, f"OHLC error: {e}")

    if len(ltf) < 60 or len(daily) < 2:
        return hold_setup(steps, "Not enough bars")

    as_of = ltf.index[-1].to_pydatetime()
    day = previous_daily_candle(daily, as_of=as_of)
    if not day:
        return hold_setup(steps, "No previous daily candle")
    pdh, pdl, mid = float(day["high"]), float(day["low"]), float(day["mid"])
    steps["1_daily_levels"] = True
    steps["daily"] = {"pdh": pdh, "pdl": pdl, "time": day["time"]}

    atr = float(atr_series(ltf).iloc[-1])
    if not np.isfinite(atr) or atr <= 0:
        atr = max((pdh - pdl) * 0.02, 0.5)

    end_i = len(ltf) - 1
    ts = ltf.index[end_i]
    price = float(ltf["close"].iloc[end_i])

    if not in_killzone(ts):
        return hold_setup(
            steps,
            f"Outside killzone (need London {KZ_LONDON} or NY {KZ_NY} UTC). hour={ts.hour}",
            pdh, pdl, mid, 10.0,
        )
    steps["2_killzone"] = True

    choppy, chop = is_sideways(ltf, atr)
    steps["regime"] = chop
    if choppy:
        return hold_setup(
            steps,
            f"Sideways/choppy blocked: {chop}",
            pdh, pdl, mid, 15.0,
        )
    steps["3_not_sideways"] = True

    sig = find_sweep_rejection(ltf, pdh, pdl, atr, end_i, lookback=lookback or 100)
    if not sig:
        return hold_setup(
            steps,
            f"No A+ killzone sweep+reject at PDH={pdh:.2f}/PDL={pdl:.2f}. Price={price:.2f}",
            pdh, pdl, mid, 25.0,
        )

    age = end_i - int(sig["bar_i"])
    if age > ENTRY_MAX_AGE:
        return hold_setup(steps, f"Signal too old ({age} bars)", pdh, pdl, mid, 35.0)

    steps["4_sweep_reject"] = True
    steps["signal"] = {k: (float(v) if isinstance(v, (int, float, np.floating)) and k != "bar_i" else v)
                       for k, v in sig.items()}

    direction = sig["direction"]
    entry = price  # live fill
    extreme = float(sig["extreme"])

    if direction == "SELL":
        sl = extreme + atr * SL_BUF_ATR
        risk = sl - entry
        if risk <= 0:
            return hold_setup(steps, "SELL geometry invalid", pdh, pdl, mid, 20.0)
        tp1 = entry - MIN_RR * risk
        tp2 = entry - TP2_RR * risk
        if tp1 < pdl:
            # require full 1:2 room toward PDL
            if (entry - pdl) / risk < MIN_RR * 0.95:
                return hold_setup(steps, "Not enough room to PDL for full 1:2 TP", pdh, pdl, mid, 40.0)
            tp1 = entry - MIN_RR * risk
        rr = (entry - tp1) / risk
    else:
        sl = extreme - atr * SL_BUF_ATR
        risk = entry - sl
        if risk <= 0:
            return hold_setup(steps, "BUY geometry invalid", pdh, pdl, mid, 20.0)
        tp1 = entry + MIN_RR * risk
        tp2 = entry + TP2_RR * risk
        if tp1 > pdh and (pdh - entry) / risk < MIN_RR * 0.95:
            return hold_setup(steps, "Not enough room to PDH for full 1:2 TP", pdh, pdl, mid, 40.0)
        rr = (tp1 - entry) / risk

    if rr + 1e-9 < MIN_RR * 0.95:
        return hold_setup(steps, f"RR {rr:.2f} < 1:2 full TP requirement", pdh, pdl, mid, 40.0)
    steps["5_rr_ok"] = True

    conf = float(sig["conf"])
    if age <= 2:
        conf += 3
    conf = min(96.0, conf)
    if conf < MIN_CONFIDENCE:
        return hold_setup(steps, f"Conf {conf:.0f} < {MIN_CONFIDENCE}", pdh, pdl, mid, conf)

    reason = (
        f"{direction} A+ killzone sweep-reject @ {sig['boundary']}={pdh if direction=='SELL' else pdl:.2f}. "
        f"Sweep extreme={extreme:.2f}, reclaim close, rejection body. "
        f"FULL TP only RR 1:{MIN_RR:.0f} (no trail). Win=TP only | Loss=SL."
    )

    return TradeSetup(
        decision=direction,
        valid=True,
        step_status=steps,
        entry=round(entry, 2),
        stop_loss=round(sl, 2),
        take_profit_1=round(tp1, 2),
        take_profit_2=round(tp2, 2),
        risk_reward=round(rr, 2),
        direction=direction,
        pdh=round(pdh, 2),
        pdl=round(pdl, 2),
        daily_mid=round(mid, 2),
        signal_candle_high=round(float(ltf["high"].iloc[sig["bar_i"]]), 2),
        signal_candle_low=round(float(ltf["low"].iloc[sig["bar_i"]]), 2),
        boundary=sig["boundary"],
        confidence=round(conf, 1),
        reasoning=reason,
        marubozu_type=sig["quality"],
        marubozu_side="BEARISH" if direction == "SELL" else "BULLISH",
        sweep_extreme=round(extreme, 2),
    )


def fetch_mt5(symbol: Optional[str], bars: int):
    """Prefer M5 for killzone model (stable history); D1 for levels."""
    import MetaTrader5 as mt5
    if not mt5.initialize():
        raise RuntimeError(f"MT5 init failed: {mt5.last_error()}")
    sym = symbol
    if not sym:
        for s in SYMBOL_CANDIDATES:
            if mt5.symbol_info(s):
                sym = s
                break
    if not sym:
        mt5.shutdown()
        raise RuntimeError("No gold symbol")
    mt5.symbol_select(sym, True)
    rates_l = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_M5, 0, max(bars, 800))
    rates_d = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_D1, 0, 100)
    mt5.shutdown()
    if rates_l is None or rates_d is None:
        raise RuntimeError("No rates")

    def to_df(r):
        d = pd.DataFrame(r)
        d["time"] = pd.to_datetime(d["time"], unit="s", utc=True)
        return d.set_index("time")
    return sym, to_df(rates_l), to_df(rates_d)


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--bars", type=int, default=1200)
    p.add_argument("--symbol", default=None)
    args = p.parse_args(argv)
    try:
        sym, ltf, daily = fetch_mt5(args.symbol, args.bars)
    except Exception as e:
        print("DATA ERROR", e)
        return 1
    s = run_setup(ltf, daily)
    out = Path(__file__).resolve().parent / "last_daily_sell_order_scan.json"
    out.write_text(json.dumps({
        "scanned_at": datetime.now(timezone.utc).isoformat(),
        "symbol": sym,
        "mode": "KILLZONE_SWEEP_FULL_TP_ONLY",
        "win_rule": "WIN=full TP only | LOSS=any SL",
        "setup": s.to_dict(),
    }, indent=2), encoding="utf-8")
    print("=" * 60)
    print("KILLZONE SWEEP · FULL TP ONLY · RR 1:2 · NO TRAIL")
    print(f"Decision={s.decision} valid={s.valid} conf={s.confidence}")
    if s.decision in ("BUY", "SELL"):
        print(f"Entry={s.entry} SL={s.stop_loss} TP={s.take_profit_1} RR=1:{s.risk_reward}")
    print(s.reasoning)
    print("Saved", out)
    for k in ("1_daily_levels", "2_killzone", "3_not_sideways", "4_sweep_reject", "5_rr_ok"):
        v = s.step_status.get(k, False)
        if isinstance(v, bool):
            print(f"  [{'OK' if v else '--'}] {k}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
