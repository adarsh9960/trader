"""
Guardeer HTF A+ Setup · L5 Liquidity + L11 Four Pillars
======================================================
Videos:
  L5  Liquidity  https://www.youtube.com/watch?v=zCj2SWbpmOk
  L11 TRUE ICT   https://www.youtube.com/watch?v=0zmD8iYhvpc
       FRACTAL + BIAS + STRUCTURE + LIQUIDITY = TRUE ICT

A+ pipeline — ALL four pillars + L5 entry rules (else HOLD):
  PILLAR 1 FRACTAL   — nested H4 / H1 / LTF structure agree (same story every TF)
  PILLAR 2 BIAS      — clear HTF bias + premium/discount dealing range (buy disc / sell prem)
  PILLAR 3 STRUCTURE — HTF BOS/CHoCH context + LTF structure break OR order block
  PILLAR 4 LIQUIDITY — H1/H4 BSL/SSL levels + fresh H1 sweep (IRL→ERL draw)
  RULES              — 1 trade/day · RR≥1:2 · conf≥78 · no chase

Standalone — does not modify live AURUM bot.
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
SWING_L, SWING_R = 2, 2
EQUAL_TOL = 0.00055
MIN_RR = 2.0
PREFER_RR = 2.0                # cap at 1:2 for full-TP hit rate (user: only full TP = win)
MIN_CONFIDENCE = 82.0          # A+ only
MAX_TRADES_PER_DAY = 1
SL_BUF_ATR = 0.12
SWEEP_MIN_ATR = 0.18
SWEEP_MAX_ATR = 2.2
MIN_SWEEP_QUALITY = 0.55       # slightly stricter sweep
MIN_WICK_RATIO = 0.38
MIN_RISK_ATR = 0.35            # vs LTF ATR
MAX_RISK_ATR = 2.0
OB_NEAR_ATR = 0.40
REQUIRE_H4_ALIGN = True
REQUIRE_SWEEP = True
REQUIRE_SB_OR_OB = True        # structure break OR order block — mandatory
REQUIRE_FRACTAL = True         # L11: nested TF structure agreement
REQUIRE_PD_ZONE = True         # L11: buy discount / sell premium (or OTE)
REQUIRE_IRL_ERL = True         # L11: sweep maps to IRL/ERL narrative
REQUIRE_KILLZONE = True        # London/NY only — avoid Asia chop / DD sessions
KZ_LONDON = (7, 12)            # UTC
KZ_NY = (12, 20)               # UTC
OTE_LO, OTE_HI = 0.618, 0.786
PD_EQ_BAND = 0.08              # ±8% of range around 0.5 = equilibrium skip zone
_DAY_TRADE_COUNT: Dict[str, int] = {}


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
    liquidity_side: str
    swept_level: float
    sweep_extreme: float
    entry_model: str           # STRUCTURE_BREAK | ORDER_BLOCK
    h4_bias: str
    h1_bias: str
    confidence: float
    reasoning: str
    fractal_aligned: bool = False
    pd_zone: str = "NONE"      # DISCOUNT | PREMIUM | EQUILIBRIUM | OTE
    irl_erl: str = "NONE"      # IRL_TO_ERL | ERL_SWEEP | NONE
    pillars: Optional[Dict[str, bool]] = None
    source: str = "smc_guardeer_l5_l11_a_plus"
    video: str = "https://www.youtube.com/watch?v=0zmD8iYhvpc"
    video_l5: str = "https://www.youtube.com/watch?v=zCj2SWbpmOk"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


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


def swing_points(df: pd.DataFrame) -> Tuple[List[Tuple[int, float]], List[Tuple[int, float]]]:
    h = df["high"].values
    l = df["low"].values
    n = len(df)
    highs, lows = [], []
    for i in range(SWING_L, n - SWING_R):
        if h[i] >= h[i - SWING_L : i + SWING_R + 1].max():
            highs.append((i, float(h[i])))
        if l[i] <= l[i - SWING_L : i + SWING_R + 1].min():
            lows.append((i, float(l[i])))
    return highs, lows


def structure_bias(df: pd.DataFrame) -> str:
    highs, lows = swing_points(df.tail(60))
    if len(highs) >= 2 and len(lows) >= 2:
        hh = highs[-1][1] >= highs[-2][1]
        hl = lows[-1][1] >= lows[-2][1]
        lh = highs[-1][1] <= highs[-2][1]
        ll = lows[-1][1] <= lows[-2][1]
        if hh and hl:
            return "BULLISH"
        if lh and ll:
            return "BEARISH"
    c = df["close"]
    if len(c) < 6:
        return "NEUTRAL"
    return "BULLISH" if float(c.iloc[-1]) > float(c.iloc[-6]) else "BEARISH"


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


def pdh_pdl(df: pd.DataFrame) -> Tuple[float, float]:
    if isinstance(df.index, pd.DatetimeIndex) and len(df) > 10:
        g = df.groupby(df.index.date)
        keys = list(g.groups.keys())
        if len(keys) >= 2:
            prev = g.get_group(keys[-2])
            return float(prev["high"].max()), float(prev["low"].min())
    tail = df.tail(40)
    return float(tail["high"].iloc[:-3].max()), float(tail["low"].iloc[:-3].min())


def h1_h4_liquidity_levels(df_h1: pd.DataFrame, df_h4: Optional[pd.DataFrame]) -> Dict[str, Any]:
    """
    Levels from H1 + H4 only (Guardeer: mark liquidity on higher TF).
    BSL = buy-side (above highs), SSL = sell-side (below lows).
    """
    df_h1 = ensure_ohlc(df_h1)
    highs1, lows1 = swing_points(df_h1.tail(120))
    sh1 = [p for _, p in highs1]
    sl1 = [p for _, p in lows1]
    pdh, pdl = pdh_pdl(df_h1)
    eqh = equal_pools(sh1)
    eql = equal_pools(sl1)

    bsl = set([pdh] + sh1[-6:] + eqh)
    ssl = set([pdl] + sl1[-6:] + eql)

    h4_bias = "NEUTRAL"
    if df_h4 is not None and len(df_h4) > 20:
        df_h4 = ensure_ohlc(df_h4)
        h4_bias = structure_bias(df_h4)
        highs4, lows4 = swing_points(df_h4.tail(80))
        for _, p in highs4[-4:]:
            bsl.add(p)
        for _, p in lows4[-4:]:
            ssl.add(p)
        # H4 session extremes
        bsl.add(float(df_h4["high"].tail(20).max()))
        ssl.add(float(df_h4["low"].tail(20).min()))

    return {
        "BSL": sorted(bsl, reverse=True)[:10],
        "SSL": sorted(ssl)[:10],
        "pdh": pdh,
        "pdl": pdl,
        "h4_bias": h4_bias,
        "h1_bias": structure_bias(df_h1),
    }


def find_liquidity_sweep(
    df: pd.DataFrame,
    bsl: List[float],
    ssl: List[float],
    atr_val: float,
    look: int = 20,
) -> Optional[Dict[str, Any]]:
    n = len(df)
    start = max(5, n - look)
    best = None
    for i in range(start, n):
        row = df.iloc[i]
        o, h, l, c = float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"])
        rng = h - l
        if rng <= 0:
            continue
        for lv in bsl:
            if h <= lv or c > lv:
                continue
            pen = h - lv
            if pen < atr_val * SWEEP_MIN_ATR or pen > atr_val * SWEEP_MAX_ATR:
                continue
            wick = h - max(o, c)
            if wick / rng < MIN_WICK_RATIO and pen < atr_val * 0.35:
                continue
            q = min(1.0, pen / max(atr_val, 1e-9) / 0.7)
            cand = {
                "side": "BSL", "supports": "SELL", "level": lv, "extreme": h,
                "bar_i": i, "bars_ago": n - 1 - i, "quality": q, "time": df.index[i],
            }
            if best is None or cand["bars_ago"] < best["bars_ago"] or (
                cand["bars_ago"] == best["bars_ago"] and q > best["quality"]
            ):
                best = cand
        for lv in ssl:
            if l >= lv or c < lv:
                continue
            pen = lv - l
            if pen < atr_val * SWEEP_MIN_ATR or pen > atr_val * SWEEP_MAX_ATR:
                continue
            wick = min(o, c) - l
            if wick / rng < MIN_WICK_RATIO and pen < atr_val * 0.35:
                continue
            q = min(1.0, pen / max(atr_val, 1e-9) / 0.7)
            cand = {
                "side": "SSL", "supports": "BUY", "level": lv, "extreme": l,
                "bar_i": i, "bars_ago": n - 1 - i, "quality": q, "time": df.index[i],
            }
            if best is None or cand["bars_ago"] < best["bars_ago"] or (
                cand["bars_ago"] == best["bars_ago"] and q > best["quality"]
            ):
                best = cand
    return best


def detect_structure_break(df: pd.DataFrame, direction: str, atr_val: float) -> Optional[Dict[str, Any]]:
    """
    Structure break / CHoCH / MSS on LTF after sweep.
    BUY: body close above recent swing high
    SELL: body close below recent swing low
    """
    if len(df) < 15:
        return None
    highs, lows = swing_points(df.tail(40))
    # need formed swings (not last 2 bars)
    highs = [(i, p) for i, p in highs if i < len(df.tail(40)) - 2]
    lows = [(i, p) for i, p in lows if i < len(df.tail(40)) - 2]
    c = float(df["close"].iloc[-1])
    prev = float(df["close"].iloc[-2])
    o = float(df["open"].iloc[-1])
    body = abs(c - o)

    if direction == "BUY":
        if not highs:
            ref = float(df["high"].iloc[-12:-2].max())
        else:
            ref = highs[-1][1]
        # also recent minor high
        ref = max(ref, float(df["high"].iloc[-10:-1].max()) * 0.9999) if False else ref
        ref = float(df["high"].iloc[-12:-2].max())
        if c > ref and prev <= ref and body >= atr_val * 0.25:
            return {"type": "STRUCTURE_BREAK_UP", "level": ref, "model": "STRUCTURE_BREAK"}
        if c > ref and body >= atr_val * 0.35:
            return {"type": "MSS_UP", "level": ref, "model": "STRUCTURE_BREAK"}
    else:
        ref = float(df["low"].iloc[-12:-2].min())
        if c < ref and prev >= ref and body >= atr_val * 0.25:
            return {"type": "STRUCTURE_BREAK_DOWN", "level": ref, "model": "STRUCTURE_BREAK"}
        if c < ref and body >= atr_val * 0.35:
            return {"type": "MSS_DOWN", "level": ref, "model": "STRUCTURE_BREAK"}
    return None


def detect_order_block(df: pd.DataFrame, direction: str, atr_val: float) -> Optional[Dict[str, Any]]:
    """
    Last opposing candle before impulse (simple OB) — entry on retest.
    """
    if len(df) < 8:
        return None
    price = float(df["close"].iloc[-1])
    n = len(df)
    for i in range(n - 5, max(2, n - 25), -1):
        c = df.iloc[i]
        nxt = df.iloc[i + 1 : min(n, i + 5)]
        if len(nxt) < 2:
            continue
        body = abs(float(c["close"]) - float(c["open"]))
        if direction == "BUY" and float(c["close"]) < float(c["open"]):
            move = float(nxt["high"].max()) - float(c["low"])
            if move < atr_val * 0.9:
                continue
            if float(nxt["close"].iloc[-1]) <= float(c["open"]):
                continue
            z_lo, z_hi = float(c["low"]), float(c["high"])
            # mitigated?
            after = df.iloc[i + 1 :]
            if (after["close"] < z_lo).any():
                continue
            # price at/near OB
            pad = atr_val * OB_NEAR_ATR
            if z_lo - pad <= price <= z_hi + pad:
                # bullish rejection preferred
                last = df.iloc[-1]
                bull = float(last["close"]) >= float(last["open"])
                return {
                    "type": "BULLISH_OB",
                    "model": "ORDER_BLOCK",
                    "low": z_lo,
                    "high": z_hi,
                    "strength": round(move / max(atr_val, 1e-9), 2),
                    "rejection": bull,
                }
        if direction == "SELL" and float(c["close"]) > float(c["open"]):
            move = float(c["high"]) - float(nxt["low"].min())
            if move < atr_val * 0.9:
                continue
            if float(nxt["close"].iloc[-1]) >= float(c["open"]):
                continue
            z_lo, z_hi = float(c["low"]), float(c["high"])
            after = df.iloc[i + 1 :]
            if (after["close"] > z_hi).any():
                continue
            pad = atr_val * OB_NEAR_ATR
            if z_lo - pad <= price <= z_hi + pad:
                last = df.iloc[-1]
                bear = float(last["close"]) <= float(last["open"])
                return {
                    "type": "BEARISH_OB",
                    "model": "ORDER_BLOCK",
                    "low": z_lo,
                    "high": z_hi,
                    "strength": round(move / max(atr_val, 1e-9), 2),
                    "rejection": bear,
                }
    return None


def day_key_from_df(df: pd.DataFrame) -> str:
    if isinstance(df.index, pd.DatetimeIndex) and len(df):
        return str(df.index[-1].date())
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


# ── Lecture 11 pillars: FRACTAL + BIAS + STRUCTURE + LIQUIDITY ────────────

def dealing_range(df: pd.DataFrame, lookback: int = 40) -> Dict[str, Any]:
    """
    Dealing range + premium / discount / OTE (L11 + ICT fib).
    Buy interest in discount / OTE; sell interest in premium / OTE.
    """
    tail = ensure_ohlc(df).tail(lookback)
    hi = float(tail["high"].max())
    lo = float(tail["low"].min())
    rng = max(hi - lo, 1e-9)
    price = float(tail["close"].iloc[-1])
    pos = (price - lo) / rng  # 0 = range low, 1 = range high
    eq_lo, eq_hi = 0.5 - PD_EQ_BAND, 0.5 + PD_EQ_BAND
    # OTE from high (buys): 61.8–78.6% retrace → pos in [1-0.786, 1-0.618] = [0.214, 0.382]
    # OTE from low (sells): 61.8–78.6% of range → pos in [0.618, 0.786]
    ote_buy = (1.0 - OTE_HI) <= pos <= (1.0 - OTE_LO)
    ote_sell = OTE_LO <= pos <= OTE_HI

    if pos < eq_lo:
        zone = "OTE_DISCOUNT" if ote_buy else "DISCOUNT"
    elif pos > eq_hi:
        zone = "OTE_PREMIUM" if ote_sell else "PREMIUM"
    else:
        zone = "EQUILIBRIUM"

    return {
        "high": hi,
        "low": lo,
        "eq": (hi + lo) / 2,
        "pos": round(pos, 3),
        "zone": zone,
        "in_ote": zone.startswith("OTE"),
        "ote_buy_band": (round(lo + (1.0 - OTE_HI) * rng, 2), round(lo + (1.0 - OTE_LO) * rng, 2)),
        "ote_sell_band": (round(lo + OTE_LO * rng, 2), round(lo + OTE_HI * rng, 2)),
    }


def pd_allows_direction(zone: str, direction: str) -> bool:
    """Buy discount/OTE_discount; sell premium/OTE_premium. Equilibrium = no A+."""
    if direction == "BUY":
        return zone in ("DISCOUNT", "OTE_DISCOUNT")
    if direction == "SELL":
        return zone in ("PREMIUM", "OTE_PREMIUM")
    return False


def fractal_alignment(
    h4_bias: str,
    h1_bias: str,
    ltf_bias: str,
    direction: str,
    ltf_structure_shift: bool = False,
) -> Dict[str, Any]:
    """
    L11 FRACTAL: same market story on nested TFs.
    H4 sets the puzzle; H1 must not fight; LTF may still reverse via CHoCH/SB
    (structure shift on LTF = fractal confirmation of the HTF story).
    """
    need = "BULLISH" if direction == "BUY" else "BEARISH"
    oppose = "BEARISH" if direction == "BUY" else "BULLISH"

    h4_ok = h4_bias == need
    h1_fight = h1_bias == oppose
    h1_ok = h1_bias in (need, "NEUTRAL") or (not h1_fight)
    # LTF ok if aligned OR structure break proves the fractal shift after sweep
    ltf_ok = ltf_bias in (need, "NEUTRAL") or ltf_structure_shift
    ltf_fight = ltf_bias == oppose and not ltf_structure_shift

    aligned = h4_ok and not h1_fight and (ltf_ok or ltf_structure_shift) and not ltf_fight
    strong = h4_ok and h1_bias == need and (ltf_bias == need or ltf_structure_shift)

    return {
        "aligned": aligned,
        "strong": strong,
        "h4_ok": h4_ok,
        "h1_ok": h1_ok and not h1_fight,
        "ltf_ok": ltf_ok,
        "ltf_structure_shift": ltf_structure_shift,
        "h4": h4_bias,
        "h1": h1_bias,
        "ltf": ltf_bias,
        "need": need,
    }


def irl_erl_narrative(
    sweep: Dict[str, Any],
    pools: Dict[str, Any],
    price: float,
    direction: str,
) -> Dict[str, Any]:
    """
    L11 LIQUIDITY delivery: after IRL (internal) or ERL (external) sweep,
    expect move toward opposite external liquidity (draw on liquidity).
    """
    side = sweep.get("side", "")
    level = float(sweep.get("level", 0))
    pdh, pdl = float(pools.get("pdh", 0)), float(pools.get("pdl", 0))

    # External = PDH/PDL or outermost BSL/SSL; Internal = equal highs/lows nearer mid-range
    bsl = pools.get("BSL") or []
    ssl = pools.get("SSL") or []
    outer_hi = max([pdh] + list(bsl[:3])) if bsl else pdh
    outer_lo = min([pdl] + list(ssl[:3])) if ssl else pdl
    mid = (outer_hi + outer_lo) / 2 if outer_hi and outer_lo else price

    is_erl = False
    if side == "BSL":
        is_erl = abs(level - outer_hi) / max(abs(outer_hi), 1e-9) < 0.0025 or level >= mid
    elif side == "SSL":
        is_erl = abs(level - outer_lo) / max(abs(outer_lo), 1e-9) < 0.0025 or level <= mid

    if direction == "BUY" and side == "SSL":
        narrative = "ERL_SWEEP_TO_BSL" if is_erl else "IRL_TO_ERL_UP"
        draw = outer_hi
    elif direction == "SELL" and side == "BSL":
        narrative = "ERL_SWEEP_TO_SSL" if is_erl else "IRL_TO_ERL_DOWN"
        draw = outer_lo
    else:
        narrative = "MISMATCH"
        draw = price

    return {
        "narrative": narrative,
        "is_erl_sweep": is_erl,
        "draw_on_liquidity": round(float(draw), 2) if draw else 0.0,
        "valid": narrative != "MISMATCH",
    }


# ── Main A+ engine ────────────────────────────────────────────────────────

def run_setup(
    df_h1: pd.DataFrame,
    df_h4: Optional[pd.DataFrame] = None,
    df_ltf: Optional[pd.DataFrame] = None,
    trades_taken_today: Optional[int] = None,
) -> TradeSetup:
    """
    Guardeer HTF A+ = L5 Liquidity + L11 Four Pillars.

    Parameters
    ----------
    df_h1 : H1 OHLC — primary liquidity map TF
    df_h4 : H4 OHLC — fractal bias + major levels
    df_ltf : M5 or M1 — structure break / order block ENTRY
    trades_taken_today : daily cap (max 1)
    """
    df_h1 = ensure_ohlc(df_h1)
    if len(df_h1) < 40:
        return _hold("Need H1 history for liquidity levels (Guardeer: H1/H4).", {}, 0.0)

    # Killzone only — avoid Asia chop / multi-skill DD sessions
    if REQUIRE_KILLZONE and isinstance(df_h1.index, pd.DatetimeIndex):
        hr = int(df_h1.index[-1].hour)
        in_kz = (KZ_LONDON[0] <= hr < KZ_LONDON[1]) or (KZ_NY[0] <= hr < KZ_NY[1])
        if not in_kz:
            return _hold(
                f"Outside London/NY killzone (hour={hr} UTC). Elite stack waits for 07–20 UTC.",
                {"killzone": False, "hour_utc": hr},
                0.0,
            )

    atr_h1 = float(atr_series(df_h1).iloc[-1] or 1.0)
    price_h1 = float(df_h1["close"].iloc[-1])
    pools = h1_h4_liquidity_levels(df_h1, df_h4)
    h4_bias = pools["h4_bias"]
    h1_bias = pools["h1_bias"]
    dr = dealing_range(df_h1, lookback=48)

    day_key = day_key_from_df(df_h1)
    if trades_taken_today is None:
        trades_taken_today = int(_DAY_TRADE_COUNT.get(day_key, 0))

    pillars = {
        "FRACTAL": False,
        "BIAS": False,
        "STRUCTURE": False,
        "LIQUIDITY": False,
    }

    steps: Dict[str, Any] = {
        "0_videos": {
            "L5_liquidity": "https://www.youtube.com/watch?v=zCj2SWbpmOk",
            "L11_true_ict": "https://www.youtube.com/watch?v=0zmD8iYhvpc",
            "formula": "FRACTAL + BIAS + STRUCTURE + LIQUIDITY = TRUE ICT",
        },
        "0_a_plus_rules": {
            "levels_tf": "H1 + H4",
            "entry_after": "STRUCTURE_BREAK or ORDER_BLOCK",
            "max_trades_day": MAX_TRADES_PER_DAY,
            "min_confidence": MIN_CONFIDENCE,
            "pillars": ["FRACTAL", "BIAS", "STRUCTURE", "LIQUIDITY"],
            "require_pd_zone": REQUIRE_PD_ZONE,
            "require_fractal": REQUIRE_FRACTAL,
        },
        "1_pillar_BIAS": {"h4": h4_bias, "h1": h1_bias, "dealing_range": {
            "zone": dr["zone"], "pos": dr["pos"], "eq": round(dr["eq"], 2),
        }},
        "2_liquidity_h1_h4": {
            "BSL": [round(x, 2) for x in pools["BSL"][:6]],
            "SSL": [round(x, 2) for x in pools["SSL"][:6]],
            "pdh": round(pools["pdh"], 2),
            "pdl": round(pools["pdl"], 2),
        },
        "3_sweep": None,
        "4_fractal": None,
        "5_entry_model": None,
        "6_irl_erl": None,
        "7_risk": None,
        "8_day": {"trades_taken_today": trades_taken_today, "max": MAX_TRADES_PER_DAY},
        "pillars": pillars,
    }

    # HARD: 1 trade / day
    if trades_taken_today >= MAX_TRADES_PER_DAY:
        return _hold(
            f"Daily limit {trades_taken_today}/{MAX_TRADES_PER_DAY} — Guardeer: ONE trade/day only.",
            steps, h4_bias=h4_bias, h1_bias=h1_bias, price=price_h1, pillars=pillars, pd_zone=dr["zone"],
        )

    # ── PILLAR 2 BIAS: clear H4 structure ──
    if REQUIRE_H4_ALIGN and h4_bias not in ("BULLISH", "BEARISH"):
        return _hold(
            f"PILLAR BIAS fail: H4={h4_bias} — L11 needs clear HTF bias (BULLISH/BEARISH).",
            steps, h4_bias=h4_bias, h1_bias=h1_bias, price=price_h1, pillars=pillars, pd_zone=dr["zone"],
        )
    pillars["BIAS"] = True  # provisional; refined after direction + PD zone

    # ── PILLAR 4 LIQUIDITY: H1 sweep of H1/H4 levels ──
    sweep = find_liquidity_sweep(df_h1, pools["BSL"], pools["SSL"], atr_h1, look=18)
    steps["3_sweep"] = (
        {
            "side": sweep["side"],
            "supports": sweep["supports"],
            "level": round(sweep["level"], 2),
            "extreme": round(sweep["extreme"], 2),
            "bars_ago": sweep["bars_ago"],
            "quality": round(sweep["quality"], 2),
        }
        if sweep
        else None
    )

    if REQUIRE_SWEEP and not sweep:
        pillars["LIQUIDITY"] = False
        steps["pillars"] = pillars
        return _hold(
            f"PILLAR LIQUIDITY fail: no H1 sweep of H1/H4 BSL/SSL. "
            f"BSL={pools['BSL'][:3]} SSL={pools['SSL'][:3]}.",
            steps, h4_bias=h4_bias, h1_bias=h1_bias, price=price_h1, pillars=pillars, pd_zone=dr["zone"],
        )

    if sweep and sweep["bars_ago"] > 5:
        return _hold(
            f"Sweep stale ({sweep['bars_ago']} H1 bars) — A+ needs fresh hunt.",
            steps, h4_bias=h4_bias, h1_bias=h1_bias, price=price_h1, pillars=pillars, pd_zone=dr["zone"],
        )

    if sweep and float(sweep.get("quality", 0)) < MIN_SWEEP_QUALITY:
        return _hold(
            f"Sweep quality {sweep.get('quality', 0):.2f} < {MIN_SWEEP_QUALITY} — not A+.",
            steps, h4_bias=h4_bias, h1_bias=h1_bias, price=price_h1, pillars=pillars, pd_zone=dr["zone"],
        )

    direction = sweep["supports"] if sweep else None
    if not direction:
        return _hold("No direction from sweep.", steps, h4_bias=h4_bias, h1_bias=h1_bias, price=price_h1, pillars=pillars, pd_zone=dr["zone"])

    # Bias must match sweep direction (L11: bias without structure is impossible; structure sets bias)
    need = "BULLISH" if direction == "BUY" else "BEARISH"
    if REQUIRE_H4_ALIGN and h4_bias != need:
        pillars["BIAS"] = False
        steps["pillars"] = pillars
        return _hold(
            f"PILLAR BIAS fail: sweep wants {direction} but H4={h4_bias} (need {need}).",
            steps, h4_bias=h4_bias, h1_bias=h1_bias, price=price_h1, pillars=pillars, pd_zone=dr["zone"],
        )

    # Premium/Discount (L11 bias execution zone)
    if REQUIRE_PD_ZONE and not pd_allows_direction(dr["zone"], direction):
        pillars["BIAS"] = False
        steps["pillars"] = pillars
        return _hold(
            f"PILLAR BIAS fail: {direction} not allowed in {dr['zone']} "
            f"(buy DISCOUNT/OTE, sell PREMIUM/OTE). pos={dr['pos']:.2f}.",
            steps, h4_bias=h4_bias, h1_bias=h1_bias, price=price_h1, pillars=pillars, pd_zone=dr["zone"],
        )
    pillars["BIAS"] = True
    pillars["LIQUIDITY"] = True

    # IRL / ERL narrative
    irl = irl_erl_narrative(sweep, pools, price_h1, direction)
    steps["6_irl_erl"] = irl
    if REQUIRE_IRL_ERL and not irl["valid"]:
        pillars["LIQUIDITY"] = False
        steps["pillars"] = pillars
        return _hold(
            f"PILLAR LIQUIDITY fail: IRL/ERL narrative mismatch ({irl['narrative']}).",
            steps, h4_bias=h4_bias, h1_bias=h1_bias, price=price_h1, pillars=pillars, pd_zone=dr["zone"],
        )

    # LTF required
    if df_ltf is None or len(df_ltf) < 30:
        return _hold(
            "LTF (M5/M1) required — fractal entry after structure break or order block.",
            steps, h4_bias=h4_bias, h1_bias=h1_bias, price=price_h1, pillars=pillars, pd_zone=dr["zone"],
        )

    ltf = ensure_ohlc(df_ltf)
    atr_ltf = float(atr_series(ltf).iloc[-1] or atr_h1 / 4)
    price = float(ltf["close"].iloc[-1])
    ltf_bias = structure_bias(ltf)

    # Prefer bars after sweep time on LTF
    if sweep and sweep.get("time") is not None:
        after = ltf[ltf.index >= pd.Timestamp(sweep["time"])]
        ltf_win = after if len(after) >= 8 else ltf
    else:
        ltf_win = ltf

    sb = detect_structure_break(ltf_win, direction, atr_ltf)
    ob = detect_order_block(ltf_win, direction, atr_ltf)

    entry_model = None
    entry_detail = None
    if sb:
        entry_model = "STRUCTURE_BREAK"
        entry_detail = sb
    elif ob and (ob.get("rejection") or ob.get("strength", 0) >= 1.0):
        entry_model = "ORDER_BLOCK"
        entry_detail = ob

    steps["5_entry_model"] = {
        "model": entry_model,
        "structure_break": sb,
        "order_block": (
            {k: (round(v, 2) if isinstance(v, float) else v) for k, v in ob.items()}
            if ob
            else None
        ),
        "ltf": "M5/M1",
    }

    # ── PILLAR 3 STRUCTURE: LTF SB or OB after HTF context ──
    if REQUIRE_SB_OR_OB and not entry_model:
        pillars["STRUCTURE"] = False
        steps["pillars"] = pillars
        return _hold(
            f"PILLAR STRUCTURE fail: H1 {sweep['side']} @ {sweep['level']:.2f} — "
            f"waiting LTF structure break OR order-block (L5+L11 entry). No chase.",
            steps, h4_bias=h4_bias, h1_bias=h1_bias, price=price, pillars=pillars, pd_zone=dr["zone"],
        )
    pillars["STRUCTURE"] = True

    # ── PILLAR 1 FRACTAL: nested TF + LTF structure shift counts as fractal confirm ──
    frac = fractal_alignment(
        h4_bias, h1_bias, ltf_bias, direction,
        ltf_structure_shift=(entry_model == "STRUCTURE_BREAK"),
    )
    # OB-only on opposing LTF micro-trend still ok if H4+H1 aligned (POI reaction)
    if not frac["aligned"] and entry_model == "ORDER_BLOCK" and frac["h4_ok"] and frac["h1_ok"]:
        frac = dict(frac)
        frac["aligned"] = True
        frac["ltf_ok"] = True
        frac["note"] = "OB retest after HTF fractal; LTF micro lag allowed"
    steps["4_fractal"] = frac
    if REQUIRE_FRACTAL and not frac["aligned"]:
        pillars["FRACTAL"] = False
        steps["pillars"] = pillars
        return _hold(
            f"PILLAR FRACTAL fail: H4={h4_bias} H1={h1_bias} LTF={ltf_bias} "
            f"(need {frac['need']} nested — L11 same story every TF).",
            steps, h4_bias=h4_bias, h1_bias=h1_bias, price=price, pillars=pillars, pd_zone=dr["zone"],
        )
    pillars["FRACTAL"] = True
    steps["pillars"] = pillars

    # Risk
    extreme = float(sweep["extreme"])
    buf = max(atr_ltf * SL_BUF_ATR, atr_h1 * 0.06, 0.2)
    entry = price

    # Prefer TP at draw-on-liquidity (opposite ERL) when RR allows
    draw = float(irl.get("draw_on_liquidity") or 0)

    if direction == "BUY":
        sl = extreme - buf
        if entry_model == "ORDER_BLOCK" and entry_detail:
            sl = min(sl, float(entry_detail["low"]) - buf)
        risk = entry - sl
        if risk < atr_ltf * MIN_RISK_ATR:
            sl = entry - atr_ltf * MIN_RISK_ATR
            risk = entry - sl
        if risk <= 0 or risk > atr_h1 * MAX_RISK_ATR:
            return _hold(f"Risk invalid/wide ({risk:.2f}).", steps, h4_bias=h4_bias, h1_bias=h1_bias, price=price, pillars=pillars, pd_zone=dr["zone"])
        tps = [x for x in pools["BSL"] if x > entry + risk * MIN_RR]
        if draw > entry + risk * MIN_RR:
            tps.append(draw)
        # Cap full TP at 1:2 — full TP hit rate over stretch runners
        tp1 = entry + MIN_RR * risk
        if tps:
            near = min(tps)
            if entry + risk * MIN_RR <= near <= entry + risk * (MIN_RR + 0.5):
                tp1 = near
        tp2 = entry + PREFER_RR * risk
    else:
        sl = extreme + buf
        if entry_model == "ORDER_BLOCK" and entry_detail:
            sl = max(sl, float(entry_detail["high"]) + buf)
        risk = sl - entry
        if risk < atr_ltf * MIN_RISK_ATR:
            sl = entry + atr_ltf * MIN_RISK_ATR
            risk = sl - entry
        if risk <= 0 or risk > atr_h1 * MAX_RISK_ATR:
            return _hold(f"Risk invalid/wide ({risk:.2f}).", steps, h4_bias=h4_bias, h1_bias=h1_bias, price=price, pillars=pillars, pd_zone=dr["zone"])
        tps = [x for x in pools["SSL"] if x < entry - risk * MIN_RR]
        if 0 < draw < entry - risk * MIN_RR:
            tps.append(draw)
        tp1 = entry - MIN_RR * risk
        if tps:
            near = max(tps)
            if entry - risk * (MIN_RR + 0.5) <= near <= entry - risk * MIN_RR:
                tp1 = near
        tp2 = entry - PREFER_RR * risk

    rr = abs(tp1 - entry) / max(risk, 1e-9)
    if rr < MIN_RR:
        tp1 = entry + MIN_RR * risk if direction == "BUY" else entry - MIN_RR * risk
        tp2 = entry + PREFER_RR * risk if direction == "BUY" else entry - PREFER_RR * risk
        rr = MIN_RR

    steps["7_risk"] = {
        "entry": round(entry, 2),
        "sl": round(sl, 2),
        "tp1": round(tp1, 2),
        "tp2": round(tp2, 2),
        "rr": round(rr, 2),
        "entry_model": entry_model,
        "draw_on_liq": round(draw, 2) if draw else None,
    }

    # A+ confidence — L11 pillars boost
    conf = 42.0
    conf += 12  # BIAS H4
    conf += 10 if dr["zone"].startswith("OTE") else 6  # PD / OTE
    conf += 12 if frac["strong"] else (8 if frac["aligned"] else 0)
    conf += 12 if sweep["quality"] >= 0.65 else 8
    conf += 10 if entry_model == "STRUCTURE_BREAK" else 8
    conf += 6 if irl.get("is_erl_sweep") else 3
    conf += 4 if sweep["bars_ago"] <= 2 else 1
    if entry_model == "ORDER_BLOCK" and entry_detail and entry_detail.get("rejection"):
        conf += 4
    conf = min(96.0, conf)

    if conf < MIN_CONFIDENCE:
        return _hold(
            f"All pillars forming but conf {conf:.0f} < {MIN_CONFIDENCE:.0f} A+ floor.",
            steps, h4_bias=h4_bias, h1_bias=h1_bias, price=price, pillars=pillars, pd_zone=dr["zone"],
        )

    # All 4 pillars must be true
    if not all(pillars.values()):
        missing = [k for k, v in pillars.items() if not v]
        return _hold(
            f"L11 incomplete pillars missing {missing}. TRUE ICT needs all four.",
            steps, h4_bias=h4_bias, h1_bias=h1_bias, price=price, pillars=pillars, pd_zone=dr["zone"],
        )

    reason = (
        f"A+ Guardeer L5+L11 TRUE ICT: FRACTAL H4/H1/LTF={h4_bias}/{h1_bias}/{ltf_bias} · "
        f"BIAS {dr['zone']} · STRUCTURE {entry_model} · LIQUIDITY {sweep['side']} "
        f"@ {sweep['level']:.2f} ({irl['narrative']}) · {direction} @ {entry:.2f} · "
        f"RR≈{rr:.1f} · 1/day · conf={conf:.0f}."
    )

    _DAY_TRADE_COUNT[day_key] = trades_taken_today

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
        liquidity_side=sweep["side"],
        swept_level=round(float(sweep["level"]), 2),
        sweep_extreme=round(extreme, 2),
        entry_model=entry_model,
        h4_bias=h4_bias,
        h1_bias=h1_bias,
        confidence=round(conf, 1),
        reasoning=reason,
        fractal_aligned=bool(frac["aligned"]),
        pd_zone=dr["zone"],
        irl_erl=irl["narrative"],
        pillars=dict(pillars),
    )


def note_trade_taken(day_key: Optional[str] = None) -> int:
    if day_key is None:
        day_key = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    _DAY_TRADE_COUNT[day_key] = int(_DAY_TRADE_COUNT.get(day_key, 0)) + 1
    return _DAY_TRADE_COUNT[day_key]


def _hold(
    msg: str,
    steps: Dict,
    h4_bias: str = "NEUTRAL",
    h1_bias: str = "NEUTRAL",
    price: float = 0.0,
    pillars: Optional[Dict[str, bool]] = None,
    pd_zone: str = "NONE",
    irl_erl: str = "NONE",
) -> TradeSetup:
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
        liquidity_side="NONE",
        swept_level=0.0,
        sweep_extreme=0.0,
        entry_model="NONE",
        h4_bias=h4_bias,
        h1_bias=h1_bias,
        confidence=30.0,
        reasoning=msg,
        fractal_aligned=bool((pillars or {}).get("FRACTAL")),
        pd_zone=pd_zone,
        irl_erl=irl_erl,
        pillars=pillars or {"FRACTAL": False, "BIAS": False, "STRUCTURE": False, "LIQUIDITY": False},
    )


# ── Data ──────────────────────────────────────────────────────────────────

def load_mt5(symbol: Optional[str] = None, bars_h1: int = 400, bars_h4: int = 200, bars_m5: int = 500):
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

    def pull(tf, n):
        r = mt5.copy_rates_from_pos(sym, tf, 0, n)
        if r is None or len(r) == 0:
            return pd.DataFrame()
        d = pd.DataFrame(r)
        d["time"] = pd.to_datetime(d["time"], unit="s", utc=True)
        return d.set_index("time")

    df_h1 = pull(mt5.TIMEFRAME_H1, bars_h1)
    df_h4 = pull(mt5.TIMEFRAME_H4, bars_h4)
    df_m5 = pull(mt5.TIMEFRAME_M5, bars_m5)
    mt5.shutdown()
    if len(df_h1) == 0:
        raise RuntimeError("No H1 data")
    return sym, df_h1, df_h4, df_m5


def main():
    ap = argparse.ArgumentParser(description="Guardeer SMC Liquidity A+ (H1/H4 levels, SB/OB entry)")
    ap.add_argument("--bars-h1", type=int, default=400)
    ap.add_argument("--bars-h4", type=int, default=200)
    ap.add_argument("--bars-m5", type=int, default=500)
    ap.add_argument("--symbol", default="")
    args = ap.parse_args()

    print("=" * 64)
    print("GUARDEER HTF A+ · L5 LIQUIDITY + L11 TRUE ICT")
    print("L5:  https://www.youtube.com/watch?v=zCj2SWbpmOk")
    print("L11: https://www.youtube.com/watch?v=0zmD8iYhvpc")
    print("FRACTAL + BIAS + STRUCTURE + LIQUIDITY | SB/OB entry | 1 trade/day")
    print("=" * 64)

    try:
        sym, df_h1, df_h4, df_m5 = load_mt5(
            args.symbol or None, args.bars_h1, args.bars_h4, args.bars_m5
        )
        print(f"MT5 {sym} H1={len(df_h1)} H4={len(df_h4)} M5={len(df_m5)}")
    except Exception as e:
        print(f"MT5 failed: {e}")
        sys.exit(1)

    setup = run_setup(df_h1, df_h4 if len(df_h4) else None, df_m5 if len(df_m5) else None)
    out = setup.to_dict()
    out["analysis_time_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    out["symbol"] = sym

    print(json.dumps(out, indent=2, default=str))
    print("-" * 64)
    print(
        f"DECISION: {setup.decision} | conf={setup.confidence} | model={setup.entry_model} | "
        f"pd={setup.pd_zone} | pillars={setup.pillars} | valid={setup.valid}"
    )
    print(setup.reasoning)

    try:
        path = __file__.replace("smc_liquidity_m1_entry.py", "last_smc_liq_m1_scan.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=2, default=str)
        print(f"Saved: {path}")
    except Exception:
        pass


if __name__ == "__main__":
    main()
