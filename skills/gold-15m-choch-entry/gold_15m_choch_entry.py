"""
GOLD 15M · CHoCH Entry Model
============================
From: https://www.youtube.com/shorts/sK-_6uIGMck
Title: GOLD 15M Trading Strategy Explained - Trading Gold on the
       15 minute timeframe with CHoCH entry model

Primary TF: M15
Model:
  1. Structure map (swings HH/HL vs LH/LL)
  2. CHoCH = body close through protective swing
  3. POI = OB / FVG after displacement
  4. Entry on pullback to POI (or near-zone confirm)
  5. SL beyond CHoCH extreme · TP 1:2+ structure

Standalone — does not modify live AURUM bot.

Usage:
  python gold_15m_choch_entry.py
  python gold_15m_choch_entry.py --bars 400
  python gold_15m_choch_entry.py --csv m15.csv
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

SYMBOL_CANDIDATES = ("XAUUSD", "GOLD", "XAUUSDm", "XAUUSD.a")
SWING_L, SWING_R = 2, 2  # M15: slightly tighter swings
MIN_RR = 2.5
CHOCH_LOOKBACK = 40
POI_NEAR_ATR = 0.25      # must be at POI — no chase
REQUIRE_IN_ZONE = True   # HARD: entry only inside FVG/OB
MAX_BARS_AFTER_CHOCH = 12  # fresher CHoCH only
SL_BUF_ATR = 0.10
DISPLACE_BODY_ATR = 0.40
REQUIRE_REAL_POI = True  # FVG or OB only
REQUIRE_HTF_ALIGN = True  # H1 must match direction (no NEUTRAL)
MIN_CHOCH_STRENGTH = 0.55
MIN_CONFIDENCE = 78.0
MAX_RISK_ATR = 2.0
PREFER_FVG = True         # FVG preferred over weak OB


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
    choch_type: str
    choch_level: float
    choch_extreme: float
    poi_type: str
    poi_zone: Tuple[float, float]
    m15_structure: str
    h1_bias: str
    confidence: float
    reasoning: str
    source: str = "gold_15m_choch_entry"
    video: str = "https://www.youtube.com/shorts/sK-_6uIGMck"

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["poi_zone"] = list(self.poi_zone)
        return d


# ── helpers ───────────────────────────────────────────────────────────────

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


def add_swings(df: pd.DataFrame, left: int = SWING_L, right: int = SWING_R) -> pd.DataFrame:
    out = df.copy()
    win = left + right + 1
    out["swing_high"] = (out["high"] == out["high"].rolling(win, center=True).max()).fillna(False)
    out["swing_low"] = (out["low"] == out["low"].rolling(win, center=True).min()).fillna(False)
    return out


def structure_label(df: pd.DataFrame) -> str:
    d = add_swings(df.tail(50))
    sh = d.loc[d["swing_high"], "high"]
    sl = d.loc[d["swing_low"], "low"]
    if len(sh) >= 2 and len(sl) >= 2:
        hh = float(sh.iloc[-1]) >= float(sh.iloc[-2])
        hl = float(sl.iloc[-1]) >= float(sl.iloc[-2])
        lh = float(sh.iloc[-1]) <= float(sh.iloc[-2])
        ll = float(sl.iloc[-1]) <= float(sl.iloc[-2])
        if hh and hl:
            return "BULLISH"
        if lh and ll:
            return "BEARISH"
    c = d["close"]
    if len(c) < 6:
        return "NEUTRAL"
    return "BULLISH" if float(c.iloc[-1]) > float(c.iloc[-6]) else "BEARISH"


def last_swings(df: pd.DataFrame, n: int = 6) -> Tuple[List[Tuple[Any, float]], List[Tuple[Any, float]]]:
    d = add_swings(df)
    highs, lows = [], []
    for ts, row in d.iterrows():
        if row["swing_high"]:
            highs.append((ts, float(row["high"])))
        if row["swing_low"]:
            lows.append((ts, float(row["low"])))
    return highs[-n:], lows[-n:]


def detect_fvg(df: pd.DataFrame) -> Optional[Dict[str, Any]]:
    if len(df) < 4:
        return None
    for i in range(len(df) - 3, max(-1, len(df) - 12), -1):
        c1, c3 = df.iloc[i], df.iloc[i + 2]
        if float(c3["low"]) > float(c1["high"]):
            return {"type": "BULLISH_FVG", "low": float(c1["high"]), "high": float(c3["low"]), "i": i}
        if float(c3["high"]) < float(c1["low"]):
            return {"type": "BEARISH_FVG", "low": float(c3["high"]), "high": float(c1["low"]), "i": i}
    return None


def detect_ob(df: pd.DataFrame, direction: str) -> Optional[Dict[str, Any]]:
    if len(df) < 6:
        return None
    for i in range(len(df) - 4, 1, -1):
        c = df.iloc[i]
        nxt = df.iloc[i + 1 : i + 4]
        body = abs(float(c["close"]) - float(c["open"]))
        if direction == "BUY" and float(c["close"]) < float(c["open"]):
            move = float(nxt["high"].max()) - float(c["low"])
            if move > body * 1.3 and float(nxt["close"].iloc[-1]) > float(c["open"]):
                return {"type": "BULLISH_OB", "low": float(c["low"]), "high": float(c["high"]), "i": i}
        if direction == "SELL" and float(c["close"]) > float(c["open"]):
            move = float(c["high"]) - float(nxt["low"].min())
            if move > body * 1.3 and float(nxt["close"].iloc[-1]) < float(c["open"]):
                return {"type": "BEARISH_OB", "low": float(c["low"]), "high": float(c["high"]), "i": i}
    return None


def find_choch(df: pd.DataFrame, atr_val: float) -> Optional[Dict[str, Any]]:
    """
    Scan recent M15 for CHoCH:
      Bullish CHoCH: close breaks above a prior swing high while structure was bearish/down-leg
      Bearish CHoCH: close breaks below a prior swing low while structure was bullish/up-leg
    Uses body close only.
    """
    d = add_swings(df.tail(CHOCH_LOOKBACK + 15)).reset_index(drop=False)
    if "time" not in d.columns and d.columns[0] != "index":
        d = d.rename(columns={d.columns[0]: "time"})
    n = len(d)
    if n < 15:
        return None

    best = None
    # Build running last confirmed swings (excluding last 2 bars for confirmation lag)
    for i in range(10, n):
        window = d.iloc[: i + 1]
        sh_idx = window.index[window["swing_high"]].tolist()
        sl_idx = window.index[window["swing_low"]].tolist()
        # only swings fully formed (not last 2 rows of full df ideally)
        sh_idx = [j for j in sh_idx if j <= i - SWING_R]
        sl_idx = [j for j in sl_idx if j <= i - SWING_R]
        if len(sh_idx) < 1 or len(sl_idx) < 1:
            continue

        cl = float(d.loc[i, "close"])
        prev_cl = float(d.loc[i - 1, "close"])
        hi = float(d.loc[i, "high"])
        lo = float(d.loc[i, "low"])
        body = abs(cl - float(d.loc[i, "open"]))
        # need some displacement character
        if body < atr_val * DISPLACE_BODY_ATR * 0.5:
            continue

        last_sh_i = sh_idx[-1]
        last_sl_i = sl_idx[-1]
        last_sh = float(d.loc[last_sh_i, "high"])
        last_sl = float(d.loc[last_sl_i, "low"])

        # prior trend proxy: was last swing low more recent in a down move?
        # Bullish CHoCH: break above last swing high with recent lower lows
        if cl > last_sh and prev_cl <= last_sh and last_sl_i > last_sh_i - 8:
            # extreme = lowest low between last swing high and choch bar
            extreme = float(d.loc[last_sh_i:i, "low"].min())
            # prefer that we had a down push first
            prior_down = float(d.loc[max(0, i - 8):i, "close"].iloc[0]) > cl * 0.998 or last_sl < last_sh
            if prior_down:
                cand = {
                    "type": "CHoCH_UP",
                    "direction": "BUY",
                    "level": last_sh,
                    "extreme": extreme,
                    "bar_i": i,
                    "time": str(d.loc[i, "time"]) if "time" in d.columns else str(i),
                    "strength": body / max(atr_val, 1e-9),
                }
                if best is None or i >= best["bar_i"]:
                    best = cand

        if cl < last_sl and prev_cl >= last_sl and last_sh_i > last_sl_i - 8:
            extreme = float(d.loc[last_sl_i:i, "high"].max())
            prior_up = float(d.loc[max(0, i - 8):i, "close"].iloc[0]) < cl * 1.002 or last_sh > last_sl
            if prior_up:
                cand = {
                    "type": "CHoCH_DOWN",
                    "direction": "SELL",
                    "level": last_sl,
                    "extreme": extreme,
                    "bar_i": i,
                    "time": str(d.loc[i, "time"]) if "time" in d.columns else str(i),
                    "strength": body / max(atr_val, 1e-9),
                }
                if best is None or i >= best["bar_i"]:
                    best = cand

    if not best:
        # fallback: break of recent swing with close
        highs, lows = last_swings(df.tail(CHOCH_LOOKBACK), 4)
        price = float(df["close"].iloc[-1])
        prev = float(df["close"].iloc[-2])
        if len(highs) >= 1 and price > highs[-1][1] and prev <= highs[-1][1]:
            extreme = float(df["low"].tail(12).min())
            return {
                "type": "CHoCH_UP",
                "direction": "BUY",
                "level": highs[-1][1],
                "extreme": extreme,
                "bar_i": len(df) - 1,
                "time": str(df.index[-1]),
                "strength": 1.0,
            }
        if len(lows) >= 1 and price < lows[-1][1] and prev >= lows[-1][1]:
            extreme = float(df["high"].tail(12).max())
            return {
                "type": "CHoCH_DOWN",
                "direction": "SELL",
                "level": lows[-1][1],
                "extreme": extreme,
                "bar_i": len(df) - 1,
                "time": str(df.index[-1]),
                "strength": 1.0,
            }
    return best


def bars_since_choch(df: pd.DataFrame, choch: Dict) -> int:
    # approximate from end
    return max(0, len(df) - 1 - int(choch.get("bar_i", len(df) - 1)))


# ── main engine ───────────────────────────────────────────────────────────

def run_setup(df_m15: pd.DataFrame, df_h1: Optional[pd.DataFrame] = None, use_htf: bool = True) -> TradeSetup:
    df = ensure_ohlc(df_m15)
    if len(df) < 40:
        return _hold("Not enough M15 bars for CHoCH model.", {}, 0.0)

    atr_val = float(atr_series(df).iloc[-1] or 1.0)
    price = float(df["close"].iloc[-1])
    m15_struct = structure_label(df)
    h1_bias = structure_label(ensure_ohlc(df_h1)) if df_h1 is not None and len(df_h1) > 30 else "NEUTRAL"

    steps: Dict[str, Any] = {
        "1_timeframe": "M15",
        "2_m15_structure": m15_struct,
        "3_h1_bias": h1_bias,
        "4_choch": None,
        "5_poi": None,
        "6_pullback_state": None,
        "7_risk": None,
    }

    choch = find_choch(df, atr_val)
    steps["4_choch"] = choch
    if not choch:
        return _hold(
            "No valid M15 CHoCH yet (need body close through protective swing). Map structure and wait.",
            steps, price, m15_struct, h1_bias,
        )

    direction = choch["direction"]

    # HARD: H1 must align (no counter-trend / no vague NEUTRAL when filter on)
    if use_htf and REQUIRE_HTF_ALIGN:
        need = "BULLISH" if direction == "BUY" else "BEARISH"
        if h1_bias != need:
            return _hold(
                f"{choch.get('type')} wants {direction} but H1={h1_bias} (need {need}). "
                f"High-ROI CHoCH only with HTF align.",
                steps, price, m15_struct, h1_bias,
            )

    if float(choch.get("strength", 0)) < MIN_CHOCH_STRENGTH:
        return _hold(
            f"CHoCH strength {choch.get('strength', 0):.2f} < {MIN_CHOCH_STRENGTH} — weak break, skip.",
            steps, price, m15_struct, h1_bias,
        )

    # Segment after CHoCH for POI
    bi = int(choch.get("bar_i", len(df) - 1))
    if bi < len(df):
        start = max(0, bi - 2)
    else:
        start = max(0, len(df) - 15)
    seg = df.iloc[start:]
    fvg = detect_fvg(seg)
    ob = detect_ob(seg, direction)

    poi = None
    if direction == "BUY":
        if fvg and "BULLISH" in fvg["type"]:
            poi = fvg
        elif (not PREFER_FVG) and ob and "BULLISH" in ob["type"]:
            poi = ob
        elif ob and "BULLISH" in ob["type"]:
            poi = ob  # allow OB only if no FVG
    else:
        if fvg and "BEARISH" in fvg["type"]:
            poi = fvg
        elif ob and "BEARISH" in ob["type"]:
            poi = ob

    if not poi:
        return _hold(
            f"{choch['type']} @ {choch['level']:.2f} but no FVG/OB POI. Wait proper zone.",
            steps, price, m15_struct, h1_bias,
        )

    # Prefer FVG for ROI; if only OB, require stronger CHoCH
    if PREFER_FVG and "OB" in poi["type"] and "FVG" not in poi["type"]:
        if float(choch.get("strength", 0)) < MIN_CHOCH_STRENGTH + 0.25:
            return _hold(
                f"OB-only POI with weak CHoCH — prefer FVG for high ROI. Skip.",
                steps, price, m15_struct, h1_bias,
            )

    steps["5_poi"] = {
        "type": poi["type"],
        "low": round(float(poi["low"]), 2),
        "high": round(float(poi["high"]), 2),
    }

    z_lo, z_hi = float(poi["low"]), float(poi["high"])
    mid = (z_lo + z_hi) / 2
    dist = abs(price - mid)
    in_zone = z_lo <= price <= z_hi
    # Also accept wick tag of zone + close still near mid
    lo_bar = float(df["low"].iloc[-1])
    hi_bar = float(df["high"].iloc[-1])
    tagged = lo_bar <= z_hi and hi_bar >= z_lo
    near = dist <= atr_val * POI_NEAR_ATR or in_zone

    # HARD: must be IN zone (not loose tag far away)
    if REQUIRE_IN_ZONE and not in_zone:
        if not (tagged and dist <= atr_val * POI_NEAR_ATR):
            steps["6_pullback_state"] = {
                "status": "WAIT_POI_RETEST",
                "distance_atr": round(dist / max(atr_val, 1e-9), 2),
                "in_zone": False,
            }
            return _hold(
                f"{choch['type']} @ {choch['level']:.2f}. MUST enter IN POI "
                f"{poi['type']} [{z_lo:.2f}-{z_hi:.2f}] — no mid-move (price {price:.2f}).",
                steps, price, m15_struct, h1_bias,
            )
        # require rejection body at POI for tag entries
        op = float(df["open"].iloc[-1])
        cl = price
        if direction == "BUY" and not (cl > op and cl > mid):
            return _hold("At POI tag but no bullish rejection body — wait confirm.", steps, price, m15_struct, h1_bias)
        if direction == "SELL" and not (cl < op and cl < mid):
            return _hold("At POI tag but no bearish rejection body — wait confirm.", steps, price, m15_struct, h1_bias)
        in_zone = True

    if not near and not in_zone:
        return _hold(
            f"Wait pullback into {poi['type']} [{z_lo:.2f}-{z_hi:.2f}] (price {price:.2f} too far).",
            steps, price, m15_struct, h1_bias,
        )

    lvl = float(choch["level"])
    if direction == "BUY" and price > lvl + atr_val * 1.2 and price > z_hi + atr_val * 0.15:
        return _hold(f"Mid-move chase blocked above CHoCH {lvl:.2f}.", steps, price, m15_struct, h1_bias)
    if direction == "SELL" and price < lvl - atr_val * 1.2 and price < z_lo - atr_val * 0.15:
        return _hold(f"Mid-move chase blocked below CHoCH {lvl:.2f}.", steps, price, m15_struct, h1_bias)

    steps["6_pullback_state"] = {
        "status": "AT_POI",
        "in_zone": in_zone,
        "distance_atr": round(dist / max(atr_val, 1e-9), 2),
    }

    buf = max(atr_val * SL_BUF_ATR, 0.05)
    entry = price
    extreme = float(choch["extreme"])
    if direction == "BUY":
        sl = min(extreme, z_lo) - buf
        risk = entry - sl
        if risk <= 0:
            return _hold("Invalid long risk after CHoCH.", steps, price, m15_struct, h1_bias)
        if risk > atr_val * MAX_RISK_ATR:
            return _hold(f"Risk {risk:.2f} > {MAX_RISK_ATR}×ATR — skip oversized SL.", steps, price, m15_struct, h1_bias)
        swing_highs = [h for _, h in last_swings(df, 5)[0]]
        tps = [h for h in swing_highs if h > entry + risk * MIN_RR]
        tp1 = min(tps) if tps else entry + MIN_RR * risk
        tp2 = max(tps) if len(tps) > 1 else entry + (MIN_RR + 1) * risk
        if tp1 <= entry:
            tp1, tp2 = entry + MIN_RR * risk, entry + (MIN_RR + 1) * risk
    else:
        sl = max(extreme, z_hi) + buf
        risk = sl - entry
        if risk <= 0:
            return _hold("Invalid short risk after CHoCH.", steps, price, m15_struct, h1_bias)
        if risk > atr_val * MAX_RISK_ATR:
            return _hold(f"Risk {risk:.2f} > {MAX_RISK_ATR}×ATR — skip oversized SL.", steps, price, m15_struct, h1_bias)
        swing_lows = [l for _, l in last_swings(df, 5)[1]]
        tps = [l for l in swing_lows if l < entry - risk * MIN_RR]
        tp1 = max(tps) if tps else entry - MIN_RR * risk
        tp2 = min(tps) if len(tps) > 1 else entry - (MIN_RR + 1) * risk
        if tp1 >= entry:
            tp1, tp2 = entry - MIN_RR * risk, entry - (MIN_RR + 1) * risk

    rr = abs(tp1 - entry) / max(risk, 1e-9)
    if rr < MIN_RR:
        tp1 = entry + MIN_RR * risk if direction == "BUY" else entry - MIN_RR * risk
        tp2 = entry + (MIN_RR + 1) * risk if direction == "BUY" else entry - (MIN_RR + 1) * risk
        rr = MIN_RR

    steps["7_risk"] = {
        "entry": round(entry, 2),
        "sl": round(sl, 2),
        "tp1": round(tp1, 2),
        "tp2": round(tp2, 2),
        "rr": round(rr, 2),
        "min_rr": MIN_RR,
    }

    conf = 55.0
    conf += 14 if choch.get("strength", 0) >= 0.7 else 8
    conf += 14 if in_zone else 0
    conf += 14 if "FVG" in poi["type"] else 6
    conf += 12 if h1_bias == ("BULLISH" if direction == "BUY" else "BEARISH") else 0
    conf = min(93.0, conf)

    if conf < MIN_CONFIDENCE:
        return _hold(
            f"CHoCH+POI conf {conf:.0f} < {MIN_CONFIDENCE:.0f} — skip marginal setup.",
            steps, price, m15_struct, h1_bias,
        )

    reason = (
        f"Gold M15 CHoCH HIGH-ROI: {choch['type']} @ {choch['level']:.2f} "
        f"(extreme {extreme:.2f}). {direction} IN {poi['type']} "
        f"[{z_lo:.2f}-{z_hi:.2f}]. H1={h1_bias} aligned. TP≥1:{MIN_RR:.1f}. RR≈{rr:.1f}."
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
        choch_type=choch["type"],
        choch_level=round(float(choch["level"]), 2),
        choch_extreme=round(extreme, 2),
        poi_type=poi["type"],
        poi_zone=(round(z_lo, 2), round(z_hi, 2)),
        m15_structure=m15_struct,
        h1_bias=h1_bias,
        confidence=round(conf, 1),
        reasoning=reason,
    )


def _hold(msg, steps, price, m15="NEUTRAL", h1="NEUTRAL") -> TradeSetup:
    return TradeSetup(
        decision="HOLD", valid=False, step_status=steps,
        entry=round(price, 2), stop_loss=0.0, take_profit_1=0.0, take_profit_2=0.0,
        risk_reward=0.0, direction="NONE", choch_type="NONE", choch_level=0.0,
        choch_extreme=0.0, poi_type="NONE", poi_zone=(0.0, 0.0),
        m15_structure=m15, h1_bias=h1, confidence=30.0, reasoning=msg,
    )


# ── data ──────────────────────────────────────────────────────────────────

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
        raise RuntimeError("No gold symbol")
    mt5.symbol_select(sym, True)
    r15 = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_M15, 0, bars)
    r1 = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_H1, 0, max(120, bars // 3))
    mt5.shutdown()
    if r15 is None or len(r15) == 0:
        raise RuntimeError("No M15 data")
    df15 = pd.DataFrame(r15)
    df15["time"] = pd.to_datetime(df15["time"], unit="s")
    df15 = df15.set_index("time")
    df1 = pd.DataFrame()
    if r1 is not None and len(r1):
        df1 = pd.DataFrame(r1)
        df1["time"] = pd.to_datetime(df1["time"], unit="s")
        df1 = df1.set_index("time")
    return sym, df15, df1


def main():
    ap = argparse.ArgumentParser(description="Gold M15 CHoCH entry model")
    ap.add_argument("--csv", default="")
    ap.add_argument("--bars", type=int, default=400)
    ap.add_argument("--symbol", default="")
    ap.add_argument("--no-htf-filter", action="store_true")
    args = ap.parse_args()

    print("=" * 62)
    print("GOLD 15M · CHoCH Entry Model")
    print("Video: https://www.youtube.com/shorts/sK-_6uIGMck")
    print("=" * 62)

    h1 = None
    if args.csv:
        df = load_csv(args.csv)
        sym = "CSV"
        print(f"CSV {args.csv}: {len(df)} bars (expect M15)")
    else:
        try:
            sym, df, h1 = load_mt5(args.symbol or None, args.bars)
            print(f"MT5 {sym} M15={len(df)} H1={len(h1) if len(h1) else 0}")
        except Exception as e:
            print(f"MT5 failed: {e}")
            sys.exit(1)

    setup = run_setup(df, h1 if h1 is not None and len(h1) else None, use_htf=not args.no_htf_filter)
    out = setup.to_dict()
    out["analysis_time_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    out["symbol"] = sym

    print(json.dumps(out, indent=2, default=str))
    print("-" * 62)
    print(f"DECISION: {setup.decision} | conf={setup.confidence} | valid={setup.valid}")
    print(setup.reasoning)

    try:
        path = __file__.replace("gold_15m_choch_entry.py", "last_gold_15m_choch_scan.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=2, default=str)
        print(f"Saved: {path}")
    except Exception:
        pass


if __name__ == "__main__":
    main()
