"""
M15 Liquidity Grab · Wick-Only Reversal (100× Tested style)
===========================================================
From: https://www.youtube.com/shorts/ud3rlnV17BA
Title: I Tested This Strategy 100 Times
Creator: TradingLab

3 steps:
  1. 15-minute timeframe
  2. Liquidity grab that closes with ONLY a wick (body does NOT close beyond level)
  3. Trade the reversal — SL beyond wick extreme, TP min 1:2

Standalone — does not modify live AURUM bot.

Usage:
  python m15_liquidity_grab_wick_100x.py
  python m15_liquidity_grab_wick_100x.py --bars 400
  python m15_liquidity_grab_wick_100x.py --csv m15.csv
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

SYMBOL_CANDIDATES = ("XAUUSD", "GOLD", "XAUUSDm", "EURUSD", "GBPUSD", "XAUUSD.a")
SWING_L, SWING_R = 2, 2
EQUAL_TOL = 0.0006
MIN_WICK_ATR = 0.55      # deep wick only — skip shallow fake grabs
MIN_WICK_RATIO = 0.52     # rejection wick ≥52% of candle range
MAX_BODY_BEYOND = 0.02   # body close must stay on correct side
MIN_RR = 3.0             # high-ROI: min 1:3 (fewer but better)
SL_BUF_ATR = 0.08
LOOK_BARS = 3            # only very fresh grabs
CONFIRM_BARS = 2
REQUIRE_CONFIRM_CANDLE = True
MIN_CONFIDENCE = 80.0
MAX_RISK_ATR = 1.6       # skip if SL wider than 1.6×ATR (low ROI / oversized risk)
# London + NY only (UTC) — skip Asia noise
LONDON_NY_UTC = (7, 21)
# only grab on confirm bar (bars_ago == 1) for highest quality
REQUIRE_BARS_AGO_MAX = 1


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
    grab_side: str
    level: float
    wick_extreme: float
    confidence: float
    reasoning: str
    source: str = "m15_liquidity_grab_wick_100x"
    video: str = "https://www.youtube.com/shorts/ud3rlnV17BA"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def ensure_ohlc(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    lower = {c.lower(): c for c in df.columns}
    ren = {}
    for n in ("open", "high", "low", "close"):
        if n not in df.columns and n in lower:
            ren[lower[n]] = n
    if ren:
        df = df.rename(columns=ren)
    for n in ("open", "high", "low", "close"):
        if n not in df.columns:
            raise ValueError(f"Missing {n}")
    if "time" in df.columns and not isinstance(df.index, pd.DatetimeIndex):
        df["time"] = pd.to_datetime(df["time"], errors="coerce")
        df = df.set_index("time")
    return df


def atr_series(df: pd.DataFrame, period: int = 14) -> pd.Series:
    h, l, c = df["high"], df["low"], df["close"]
    tr = pd.concat([(h - l), (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(span=period, adjust=False).mean()


def swing_levels(df: pd.DataFrame) -> Tuple[List[float], List[float]]:
    h = df["high"].values
    l = df["low"].values
    n = len(df)
    highs, lows = [], []
    for i in range(SWING_L, n - SWING_R):
        if h[i] >= h[i - SWING_L : i + SWING_R + 1].max():
            highs.append(float(h[i]))
        if l[i] <= l[i - SWING_L : i + SWING_R + 1].min():
            lows.append(float(l[i]))
    return highs[-8:], lows[-8:]


def equal_pools(vals: List[float], tol: float = EQUAL_TOL) -> List[float]:
    if len(vals) < 2:
        return []
    pools, used = [], set()
    arr = np.array(vals, dtype=float)
    for i, v in enumerate(arr):
        if i in used:
            continue
        cluster = [v]
        for j in range(i + 1, len(arr)):
            if abs(arr[j] - v) / max(abs(v), 1e-9) <= tol:
                cluster.append(arr[j])
                used.add(j)
        if len(cluster) >= 2:
            pools.append(float(np.mean(cluster)))
    return pools


def liquidity_levels(df: pd.DataFrame) -> Dict[str, List[float]]:
    sh, sl = swing_levels(df.tail(80))
    bsl = sorted(set(sh + equal_pools(sh)), reverse=True)[:6]
    ssl = sorted(set(sl + equal_pools(sl)))[:6]
    # session extremes as extra pools
    tail = df.tail(32)
    bsl = sorted(set(bsl + [float(tail["high"].max())]), reverse=True)[:6]
    ssl = sorted(set(ssl + [float(tail["low"].min())]))[:6]
    return {"BSL": bsl, "SSL": ssl}


def is_wick_only_grab(
    o: float, h: float, l: float, c: float,
    level: float,
    side: str,
    atr_val: float,
) -> Optional[Dict[str, Any]]:
    """
    side BSL (high grab): high > level, close < level (body not above)
    side SSL (low grab): low < level, close > level (body not below)
    """
    min_pen = atr_val * MIN_WICK_ATR
    body_top = max(o, c)
    body_bot = min(o, c)
    rng = h - l
    if rng <= 0:
        return None

    if side == "BSL":
        if h <= level:
            return None
        pen = h - level
        if pen < min_pen:
            return None
        # body must NOT close above level
        if c > level + atr_val * MAX_BODY_BEYOND:
            return None
        if body_top > level + atr_val * 0.15 and c > level:
            # strong body through = breakout, invalid
            if (body_top - level) > atr_val * 0.2 and c > level:
                return None
        upper_wick = h - body_top
        wick_ratio = upper_wick / rng
        # HARD: deep wick + visible rejection (not tiny shadow)
        if wick_ratio < MIN_WICK_RATIO and pen < atr_val * 0.55:
            return None
        if wick_ratio < 0.35:
            return None
        return {
            "side": "BSL",
            "trade": "SELL",
            "level": level,
            "extreme": h,
            "penetration": pen,
            "wick_ratio": wick_ratio,
        }

    if side == "SSL":
        if l >= level:
            return None
        pen = level - l
        if pen < min_pen:
            return None
        if c < level - atr_val * MAX_BODY_BEYOND:
            return None
        if body_bot < level - atr_val * 0.15 and c < level:
            if (level - body_bot) > atr_val * 0.2 and c < level:
                return None
        lower_wick = body_bot - l
        wick_ratio = lower_wick / rng
        if wick_ratio < MIN_WICK_RATIO and pen < atr_val * 0.55:
            return None
        if wick_ratio < 0.35:
            return None
        return {
            "side": "SSL",
            "trade": "BUY",
            "level": level,
            "extreme": l,
            "penetration": pen,
            "wick_ratio": wick_ratio,
        }
    return None


def find_recent_grab(df: pd.DataFrame, atr_val: float) -> Optional[Dict[str, Any]]:
    levels = liquidity_levels(df)
    best = None
    n = len(df)
    start = max(SWING_L + SWING_R + 5, n - LOOK_BARS - 1)

    for i in range(start, n):
        row = df.iloc[i]
        o, h, l, c = float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"])
        for lv in levels["BSL"]:
            g = is_wick_only_grab(o, h, l, c, lv, "BSL", atr_val)
            if g:
                g["bar_i"] = i
                g["bars_ago"] = n - 1 - i
                g["time"] = str(df.index[i])
                score = g["penetration"] / max(atr_val, 1e-9) + g["wick_ratio"] + (0.5 if g["bars_ago"] <= 2 else 0)
                g["score"] = score
                if best is None or (g["bars_ago"] <= best.get("bars_ago", 99) and score >= best.get("score", 0) * 0.85):
                    if best is None or g["bars_ago"] < best["bars_ago"] or score > best["score"]:
                        best = g
        for lv in levels["SSL"]:
            g = is_wick_only_grab(o, h, l, c, lv, "SSL", atr_val)
            if g:
                g["bar_i"] = i
                g["bars_ago"] = n - 1 - i
                g["time"] = str(df.index[i])
                score = g["penetration"] / max(atr_val, 1e-9) + g["wick_ratio"] + (0.5 if g["bars_ago"] <= 2 else 0)
                g["score"] = score
                if best is None or g["bars_ago"] < best.get("bars_ago", 99) or (
                    g["bars_ago"] == best.get("bars_ago") and score > best.get("score", 0)
                ):
                    best = g
    return best


def confirmation_ok(df: pd.DataFrame, grab: Dict[str, Any]) -> Tuple[bool, str]:
    """
    HARD confirmation after wick grab:
      - Grab cannot be the live forming bar alone (need ≥1 closed bar after)
      - At least one confirm candle with body in trade direction
      - Confirm close holds the correct side of the grab level
      - Price must not re-break the wick extreme with body
    """
    i = grab["bar_i"]
    n = len(df)
    direction = grab["trade"]
    level = float(grab["level"])
    extreme = float(grab["extreme"])

    if REQUIRE_CONFIRM_CANDLE and i >= n - 1:
        return False, "grab is current bar — wait for confirmation candle close"

    if i >= n - 1:
        return True, "live_grab_allowed"

    # Need at least one bar after grab
    after = df.iloc[i + 1 : min(n, i + 1 + CONFIRM_BARS + 1)]
    if len(after) < 1:
        return False, "no bar after grab for confirmation"

    confirm_body = False
    for j in range(len(after)):
        row = after.iloc[j]
        o, c = float(row["open"]), float(row["close"])
        body_bull = c > o
        body_bear = c < o
        if direction == "BUY":
            if body_bull and c > level:
                confirm_body = True
            if c < level and j == len(after) - 1:
                return False, "confirm failed — closed back under grab level"
        else:
            if body_bear and c < level:
                confirm_body = True
            if c > level and j == len(after) - 1:
                return False, "confirm failed — closed back above grab level"

    if REQUIRE_CONFIRM_CANDLE and not confirm_body:
        return False, "no directional confirmation candle after wick grab"

    cl = float(df["close"].iloc[-1])
    if direction == "BUY" and cl < extreme:
        return False, "price re-broke SSL wick extreme"
    if direction == "SELL" and cl > extreme:
        return False, "price re-broke BSL wick extreme"

    # Prefer entry still near level (no mid-move chase after grab)
    atr_est = abs(float(df["high"].iloc[-1]) - float(df["low"].iloc[-1])) or 1.0
    if direction == "BUY" and cl > level + atr_est * 2.5:
        return False, "chased too far above SSL after grab — wait pullback"
    if direction == "SELL" and cl < level - atr_est * 2.5:
        return False, "chased too far below BSL after grab — wait pullback"

    return True, "confirm_ok"


def structure_bias_simple(df: pd.DataFrame) -> str:
    """HH/HL vs LH/LL for optional with-trend filter."""
    if len(df) < 20:
        return "NEUTRAL"
    c = df["close"]
    hi = float(df["high"].tail(20).max())
    lo = float(df["low"].tail(20).min())
    mid = (hi + lo) / 2
    px = float(c.iloc[-1])
    slope = float(c.iloc[-1] - c.iloc[-10])
    if px > mid and slope > 0:
        return "BULLISH"
    if px < mid and slope < 0:
        return "BEARISH"
    return "NEUTRAL"


def run_setup(df: pd.DataFrame) -> TradeSetup:
    df = ensure_ohlc(df)
    if len(df) < 40:
        return _hold("Not enough M15 bars for liquidity-grab model.", {}, 0.0)

    atr_val = float(atr_series(df).iloc[-1] or 1.0)
    price = float(df["close"].iloc[-1])
    levels = liquidity_levels(df)
    bias = structure_bias_simple(df)

    steps: Dict[str, Any] = {
        "1_timeframe": "M15",
        "1b_session": "LONDON_NY_ONLY",
        "2_liquidity_levels": {
            "BSL": [round(x, 2) for x in levels["BSL"][:5]],
            "SSL": [round(x, 2) for x in levels["SSL"][:5]],
        },
        "3_wick_grab": None,
        "4_body_rule": "Body must NOT close beyond level (wick-only grab)",
        "5_confirmation": None,
        "6_risk": None,
    }

    # Session filter — only high-volume gold hours
    if isinstance(df.index, pd.DatetimeIndex) and len(df):
        ts = df.index[-1]
        h = int(ts.hour) if getattr(ts, "hour", None) is not None else -1
        if h >= 0 and not (LONDON_NY_UTC[0] <= h < LONDON_NY_UTC[1]):
            return _hold(
                f"OFF_SESSION hour={h:02d} UTC. m15_liq_grab only London/NY "
                f"({LONDON_NY_UTC[0]:02d}:00–{LONDON_NY_UTC[1]:02d}:00 UTC) for higher ROI.",
                steps, price,
            )

    grab = find_recent_grab(df, atr_val)
    steps["3_wick_grab"] = (
        {
            "side": grab["side"],
            "trade": grab["trade"],
            "level": round(grab["level"], 2),
            "extreme": round(grab["extreme"], 2),
            "penetration": round(grab["penetration"], 3),
            "wick_ratio": round(grab["wick_ratio"], 2),
            "bars_ago": grab["bars_ago"],
            "time": grab["time"],
        }
        if grab
        else None
    )

    if not grab:
        return _hold(
            "No wick-only liquidity grab on M15. Need wick beyond swing/equal H-L with body closed back inside.",
            steps, price,
        )

    if grab["bars_ago"] > LOOK_BARS:
        return _hold(
            f"Grab found but too old ({grab['bars_ago']} bars). Wait for fresh M15 stop-hunt.",
            steps, price,
        )

    conf_ok, conf_msg = confirmation_ok(df, grab)
    steps["5_confirmation"] = {"holds": conf_ok, "detail": conf_msg}
    if not conf_ok:
        return _hold(
            f"{grab['side']} wick grab @ {grab['level']:.2f} — confirmation failed: {conf_msg}. "
            f"Need deeper wick + directional confirm candle (no mid-move chase).",
            steps, price,
        )

    # Hard quality: deep wick only
    if float(grab.get("wick_ratio", 0)) < MIN_WICK_RATIO:
        return _hold(
            f"Wick ratio {grab.get('wick_ratio', 0):.2f} < {MIN_WICK_RATIO} — shallow rejection, skip.",
            steps, price,
        )
    if grab["bars_ago"] > REQUIRE_BARS_AGO_MAX:
        return _hold(
            f"Grab {grab['bars_ago']} bars ago — only bars_ago≤{REQUIRE_BARS_AGO_MAX} for high ROI.",
            steps, price,
        )

    direction = grab["trade"]
    # Prefer with-trend reversals (SSL grab in uptrend / BSL grab in downtrend)
    if direction == "BUY" and bias == "BEARISH":
        return _hold(
            f"SSL grab BUY but structure BEARISH — low ROI counter-trend skip.",
            steps, price,
        )
    if direction == "SELL" and bias == "BULLISH":
        return _hold(
            f"BSL grab SELL but structure BULLISH — low ROI counter-trend skip.",
            steps, price,
        )

    entry = price
    buf = max(atr_val * SL_BUF_ATR, 0.05)
    extreme = float(grab["extreme"])

    if direction == "BUY":
        sl = extreme - buf
        risk = entry - sl
        if risk <= 0:
            return _hold("Invalid long risk after SSL grab.", steps, price)
        if risk > atr_val * MAX_RISK_ATR:
            return _hold(
                f"Risk {risk:.2f} > {MAX_RISK_ATR}×ATR — oversized SL, low ROI. Skip.",
                steps, price,
            )
        tps = [x for x in levels["BSL"] if x > entry + risk * MIN_RR]
        tp1 = min(tps) if tps else entry + MIN_RR * risk
        tp2 = max(tps) if len(tps) > 1 else entry + (MIN_RR + 1) * risk
        if tp1 <= entry:
            tp1, tp2 = entry + MIN_RR * risk, entry + (MIN_RR + 1) * risk
    else:
        sl = extreme + buf
        risk = sl - entry
        if risk <= 0:
            return _hold("Invalid short risk after BSL grab.", steps, price)
        if risk > atr_val * MAX_RISK_ATR:
            return _hold(
                f"Risk {risk:.2f} > {MAX_RISK_ATR}×ATR — oversized SL, low ROI. Skip.",
                steps, price,
            )
        tps = [x for x in levels["SSL"] if x < entry - risk * MIN_RR]
        tp1 = max(tps) if tps else entry - MIN_RR * risk
        tp2 = min(tps) if len(tps) > 1 else entry - (MIN_RR + 1) * risk
        if tp1 >= entry:
            tp1, tp2 = entry - MIN_RR * risk, entry - (MIN_RR + 1) * risk

    rr = abs(tp1 - entry) / max(risk, 1e-9)
    if rr < MIN_RR:
        tp1 = entry + MIN_RR * risk if direction == "BUY" else entry - MIN_RR * risk
        tp2 = entry + (MIN_RR + 1) * risk if direction == "BUY" else entry - (MIN_RR + 1) * risk
        rr = MIN_RR

    steps["6_risk"] = {
        "entry": round(entry, 2),
        "sl": round(sl, 2),
        "tp1": round(tp1, 2),
        "tp2": round(tp2, 2),
        "rr": round(rr, 2),
        "risk_points": round(risk, 2),
        "min_rr": MIN_RR,
    }

    conf = 58.0
    conf += min(18, grab["wick_ratio"] * 25)
    conf += min(12, grab["penetration"] / max(atr_val, 1e-9) * 10)
    conf += 12 if grab["bars_ago"] == 1 else 6
    conf += 8  # confirm candle
    conf = min(92.0, conf)

    if conf < MIN_CONFIDENCE:
        return _hold(
            f"Grab+confirm present but conf {conf:.0f} < {MIN_CONFIDENCE:.0f} — need A+ wick.",
            steps, price,
        )

    reason = (
        f"M15 liq grab HIGH-ROI: {grab['side']} @ {grab['level']:.2f} "
        f"wick {extreme:.2f} (ratio={grab['wick_ratio']:.2f}). Confirm OK. "
        f"{direction} reverse. SL beyond wick, TP≥1:{MIN_RR:.0f}. RR≈{rr:.1f}."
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
        grab_side=grab["side"],
        level=round(float(grab["level"]), 2),
        wick_extreme=round(extreme, 2),
        confidence=round(conf, 1),
        reasoning=reason,
    )


def _hold(msg: str, steps: Dict, price: float) -> TradeSetup:
    return TradeSetup(
        decision="HOLD",
        valid=False,
        step_status=steps,
        entry=round(price, 2),
        stop_loss=0.0,
        take_profit_1=0.0,
        take_profit_2=0.0,
        risk_reward=0.0,
        direction="NONE",
        grab_side="NONE",
        level=0.0,
        wick_extreme=0.0,
        confidence=30.0,
        reasoning=msg,
    )


def load_csv(path: str) -> pd.DataFrame:
    return ensure_ohlc(pd.read_csv(path))


def load_mt5(symbol: Optional[str] = None, bars: int = 400):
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
        raise RuntimeError("No symbol found")
    mt5.symbol_select(sym, True)
    rates = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_M15, 0, bars)
    mt5.shutdown()
    if rates is None or len(rates) == 0:
        raise RuntimeError("No M15 data")
    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df["time"], unit="s")
    df = df.set_index("time")
    return sym, df


def main():
    ap = argparse.ArgumentParser(description="M15 wick-only liquidity grab (TradingLab 100×)")
    ap.add_argument("--csv", default="")
    ap.add_argument("--bars", type=int, default=400)
    ap.add_argument("--symbol", default="")
    args = ap.parse_args()

    print("=" * 62)
    print("M15 Liquidity Grab · Wick-Only Reversal (100× style)")
    print("Video: https://www.youtube.com/shorts/ud3rlnV17BA")
    print("=" * 62)

    if args.csv:
        df = load_csv(args.csv)
        sym = "CSV"
        print(f"CSV {args.csv}: {len(df)} bars (expect M15)")
    else:
        try:
            sym, df = load_mt5(args.symbol or None, args.bars)
            print(f"MT5 {sym} M15={len(df)}")
        except Exception as e:
            print(f"MT5 failed: {e}")
            sys.exit(1)

    setup = run_setup(df)
    out = setup.to_dict()
    out["analysis_time_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    out["symbol"] = sym

    print(json.dumps(out, indent=2, default=str))
    print("-" * 62)
    print(f"DECISION: {setup.decision} | conf={setup.confidence} | valid={setup.valid}")
    print(setup.reasoning)

    try:
        path = __file__.replace("m15_liquidity_grab_wick_100x.py", "last_m15_liq_grab_scan.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=2, default=str)
        print(f"Saved: {path}")
    except Exception:
        pass


if __name__ == "__main__":
    main()
