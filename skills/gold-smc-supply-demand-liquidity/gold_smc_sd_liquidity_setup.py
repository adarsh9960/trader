"""
Gold Trading Strategy · SMC + Supply/Demand + Liquidity (XAUUSD)
================================================================
Standalone setup engine from:
  https://www.youtube.com/shorts/7HD5ZG2MmeQ
  Title: Gold Trading Strategy Explained - SMC, Supply and demand,
         liquidity xauusd trade breakdown

Does NOT modify live AURUM config/main.

Confluence stack:
  1. HTF structure bias (SMC)
  2. Fresh supply / demand zones
  3. Liquidity pools (PDH/PDL, EQH/EQL, swings)
  4. Optional liquidity sweep into zone
  5. Displacement + CHoCH confirmation
  6. Entry at zone · SL beyond zone · TP opposite liquidity

Usage:
  python gold_smc_sd_liquidity_setup.py
  python gold_smc_sd_liquidity_setup.py --bars 800
  python gold_smc_sd_liquidity_setup.py --csv ohlc.csv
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
SWING_L, SWING_R = 3, 3
EQUAL_TOL = 0.0008
MIN_RR = 2.0
ZONE_LOOKBACK = 80
IMPULSE_ATR = 1.1
ZONE_TOUCH_ATR = 0.35
SL_BUF_ATR = 0.12
# HARD quality rails (loss-reduction)
MIN_CONFIDENCE = 80.0
MAX_TRADES_PER_DAY = 2       # user rail: max 2/day
ADX_LEN = 14
ADX_FLAT_MAX = 20.0          # ADX < 20 = flat — no trade
REQUIRE_SWEEP = True         # must have liquidity sweep
REQUIRE_ZONE = True          # must be at S/D zone
REQUIRE_DISP_AND_CHOCH = False  # need disp OR choch confirmation
MIN_SWEEP_QUALITY = 0.50
MIN_ZONE_STRENGTH = 1.1
# Module day counter (standalone scans); backtest should pass trades_taken_today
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
    zone_type: str
    zone: Tuple[float, float]
    liquidity_context: str
    swept_level: float
    htf_bias: str
    confidence: float
    reasoning: str
    source: str = "gold_smc_sd_liquidity"
    video: str = "https://www.youtube.com/shorts/7HD5ZG2MmeQ"

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["zone"] = list(self.zone)
        return d


# ── OHLC helpers ──────────────────────────────────────────────────────────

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


def swing_flags(df: pd.DataFrame) -> pd.DataFrame:
    out = df.copy()
    win = SWING_L + SWING_R + 1
    out["swing_high"] = (out["high"] == out["high"].rolling(win, center=True).max()).fillna(False)
    out["swing_low"] = (out["low"] == out["low"].rolling(win, center=True).min()).fillna(False)
    return out


def structure_bias(df: pd.DataFrame, lookback: int = 40) -> str:
    d = swing_flags(df.tail(lookback + 15))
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
    if len(c) < 8:
        return "NEUTRAL"
    return "BULLISH" if float(c.iloc[-1]) > float(c.iloc[-8]) else "BEARISH"


def pdh_pdl(df: pd.DataFrame) -> Tuple[float, float]:
    if isinstance(df.index, pd.DatetimeIndex) and len(df) > 20:
        g = df.groupby(df.index.date)
        keys = list(g.groups.keys())
        if len(keys) >= 2:
            prev = g.get_group(keys[-2])
            return float(prev["high"].max()), float(prev["low"].min())
    tail = df.tail(60)
    return float(tail["high"].iloc[:-5].max()), float(tail["low"].iloc[:-5].min())


def equal_pools(series: pd.Series, tol: float = EQUAL_TOL) -> List[float]:
    vals = series.dropna().astype(float).values
    pools, used = [], set()
    for i, v in enumerate(vals):
        if i in used:
            continue
        cluster = [v]
        for j in range(i + 1, len(vals)):
            if abs(vals[j] - v) / max(abs(v), 1e-9) <= tol:
                cluster.append(vals[j])
                used.add(j)
        if len(cluster) >= 2:
            pools.append(float(np.mean(cluster)))
    return pools[-6:]


# ── Supply / Demand zones ─────────────────────────────────────────────────

def find_supply_demand_zones(df: pd.DataFrame, atr_val: float) -> Dict[str, List[Dict]]:
    """
    Demand: last down/base candle(s) before strong bullish impulse.
    Supply: last up/base candle(s) before strong bearish impulse.
    Fresh if price has not fully traded through zone after creation.
    """
    demand, supply = [], []
    n = len(df)
    if n < 15:
        return {"demand": [], "supply": []}

    start = max(5, n - ZONE_LOOKBACK)
    for i in range(start, n - 4):
        c0 = df.iloc[i]
        # impulse window after base
        future = df.iloc[i + 1 : i + 5]
        if len(future) < 3:
            continue
        impulse_up = float(future["high"].max()) - float(c0["low"])
        impulse_dn = float(c0["high"]) - float(future["low"].min())
        base_range = float(c0["high"]) - float(c0["low"])
        if base_range <= 0:
            continue

        # Demand: base then rally
        if impulse_up >= atr_val * IMPULSE_ATR and float(future["close"].iloc[-1]) > float(c0["close"]):
            # prefer bearish or small base candle before up
            if float(c0["close"]) <= float(c0["open"]) * 1.001 or base_range < atr_val * 0.9:
                zone = {
                    "type": "DEMAND",
                    "low": float(c0["low"]),
                    "high": float(c0["high"]),
                    "index": i,
                    "strength": round(impulse_up / max(atr_val, 1e-9), 2),
                }
                # fresh if after i price low never closed fully below zone low then ran away
                after = df.iloc[i + 1 :]
                mitigated = (after["low"] < zone["low"] - atr_val * 0.05).any() and (
                    after["close"] < zone["low"]
                ).any()
                zone["fresh"] = not bool(mitigated)
                demand.append(zone)

        # Supply: base then drop
        if impulse_dn >= atr_val * IMPULSE_ATR and float(future["close"].iloc[-1]) < float(c0["close"]):
            if float(c0["close"]) >= float(c0["open"]) * 0.999 or base_range < atr_val * 0.9:
                zone = {
                    "type": "SUPPLY",
                    "low": float(c0["low"]),
                    "high": float(c0["high"]),
                    "index": i,
                    "strength": round(impulse_dn / max(atr_val, 1e-9), 2),
                }
                after = df.iloc[i + 1 :]
                mitigated = (after["high"] > zone["high"] + atr_val * 0.05).any() and (
                    after["close"] > zone["high"]
                ).any()
                zone["fresh"] = not bool(mitigated)
                supply.append(zone)

    # keep strongest recent zones
    demand = sorted(demand, key=lambda z: (z["fresh"], z["strength"], z["index"]), reverse=True)[:8]
    supply = sorted(supply, key=lambda z: (z["fresh"], z["strength"], z["index"]), reverse=True)[:8]
    return {"demand": demand, "supply": supply}


def price_at_zone(price: float, low: float, high: float, atr_val: float) -> bool:
    pad = atr_val * ZONE_TOUCH_ATR
    return (low - pad) <= price <= (high + pad)


def recent_sweep(
    df: pd.DataFrame,
    bsl: List[float],
    ssl: List[float],
    atr_val: float,
    look: int = 20,
) -> Optional[Dict[str, Any]]:
    win = df.tail(look).reset_index(drop=True)
    best = None
    for i, row in win.iterrows():
        hi, lo, cl = float(row["high"]), float(row["low"]), float(row["close"])
        for lv in bsl:
            if hi > lv and cl < lv:
                depth = (hi - lv) / max(atr_val, 1e-9)
                if 0.05 < depth < 3.0:
                    q = min(1.0, depth / 0.7)
                    cand = {"side": "BSL", "level": lv, "extreme": hi, "quality": q, "rel": int(i), "supports": "SELL"}
                    if best is None or int(i) >= best["rel"]:
                        best = cand
        for lv in ssl:
            if lo < lv and cl > lv:
                depth = (lv - lo) / max(atr_val, 1e-9)
                if 0.05 < depth < 3.0:
                    q = min(1.0, depth / 0.7)
                    cand = {"side": "SSL", "level": lv, "extreme": lo, "quality": q, "rel": int(i), "supports": "BUY"}
                    if best is None or int(i) >= best["rel"]:
                        best = cand
    if not best:
        return None
    best["bar_iloc_from_end"] = look - 1 - best["rel"]
    return best


def displacement(df: pd.DataFrame, from_end: int, direction: str, atr_val: float) -> Optional[Dict]:
    start = max(0, len(df) - 1 - max(from_end, 0) - 2)
    seg = df.iloc[start:]
    for i in range(len(seg)):
        c = seg.iloc[i]
        body = abs(float(c["close"]) - float(c["open"]))
        rng = float(c["high"]) - float(c["low"])
        if rng <= 0 or body < atr_val * 0.45:
            continue
        if body / rng < 0.45:
            continue
        bull = float(c["close"]) > float(c["open"])
        if direction == "BUY" and bull:
            return {"body": round(body, 2), "index": start + i}
        if direction == "SELL" and not bull:
            return {"body": round(body, 2), "index": start + i}
    return None


def choch_hint(df: pd.DataFrame, direction: str) -> Optional[Dict]:
    seg = df.tail(25)
    if len(seg) < 8:
        return None
    if direction == "BUY":
        ref = float(seg["high"].iloc[:-2].max())
        if float(seg["close"].iloc[-1]) > ref:
            return {"type": "MSS_UP", "level": ref}
    else:
        ref = float(seg["low"].iloc[:-2].min())
        if float(seg["close"].iloc[-1]) < ref:
            return {"type": "MSS_DOWN", "level": ref}
    return None


def adx_value(df: pd.DataFrame, period: int = ADX_LEN) -> float:
    high, low, close = df["high"], df["low"], df["close"]
    up = high.diff()
    down = -low.diff()
    plus_dm = np.where((up > down) & (up > 0), up, 0.0)
    minus_dm = np.where((down > up) & (down > 0), down, 0.0)
    tr = pd.concat([
        (high - low),
        (high - close.shift()).abs(),
        (low - close.shift()).abs(),
    ], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / period, adjust=False).mean()
    plus_di = 100 * pd.Series(plus_dm, index=df.index).ewm(alpha=1 / period, adjust=False).mean() / (atr + 1e-12)
    minus_di = 100 * pd.Series(minus_dm, index=df.index).ewm(alpha=1 / period, adjust=False).mean() / (atr + 1e-12)
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di + 1e-12)
    adx = dx.ewm(alpha=1 / period, adjust=False).mean()
    v = float(adx.iloc[-1]) if len(adx) else 0.0
    return v if not np.isnan(v) else 0.0


def is_flat_or_mixed(df: pd.DataFrame, bias: str) -> Tuple[bool, str, Dict[str, Any]]:
    """No trade if ADX flat or structure mixed/neutral without clear trend."""
    adx = adx_value(df)
    detail = {"adx": round(adx, 1), "bias": bias}
    if adx < ADX_FLAT_MAX:
        return True, f"ADX flat ({adx:.1f}<{ADX_FLAT_MAX})", detail
    if bias in ("NEUTRAL", "MIXED", "RANGING"):
        return True, f"Mixed/flat structure bias={bias}", detail
    return False, "ok", detail


# ── Main engine ───────────────────────────────────────────────────────────

def run_setup(
    df: pd.DataFrame,
    htf_df: Optional[pd.DataFrame] = None,
    trades_taken_today: Optional[int] = None,
) -> TradeSetup:
    """
    HARD rules:
      - Require liquidity sweep + S/D zone
      - Confidence ≥ 75
      - Max 2 trades per day
      - No trade if ADX flat / mixed structure
    """
    df = ensure_ohlc(df)
    if len(df) < 50:
        return _hold("Not enough candles for gold SMC S/D liquidity scan.", {}, price=0.0)

    atr_val = float(atr_series(df).iloc[-1] or 1.0)
    price = float(df["close"].iloc[-1])
    bias_src = ensure_ohlc(htf_df) if htf_df is not None and len(htf_df) > 30 else df
    bias = structure_bias(bias_src)

    # Day key for max 2/day
    day_key = "unknown"
    if isinstance(df.index, pd.DatetimeIndex) and len(df):
        day_key = str(df.index[-1].date())
    if trades_taken_today is None:
        trades_taken_today = int(_DAY_TRADE_COUNT.get(day_key, 0))

    steps: Dict[str, Any] = {
        "1_htf_bias_smc": bias,
        "1b_quality_rails": {
            "min_confidence": MIN_CONFIDENCE,
            "max_trades_day": MAX_TRADES_PER_DAY,
            "trades_taken_today": trades_taken_today,
            "require_sweep": REQUIRE_SWEEP,
            "require_zone": REQUIRE_ZONE,
            "adx_flat_max": ADX_FLAT_MAX,
        },
        "2_supply_demand": {},
        "3_liquidity": {},
        "4_sweep": None,
        "5_zone_touch": None,
        "6_confirmation": {},
        "7_risk": None,
    }

    # HARD: max 2 trades / day
    if trades_taken_today >= MAX_TRADES_PER_DAY:
        return _hold(
            f"Daily limit reached for gold_smc_sd_liq ({trades_taken_today}/{MAX_TRADES_PER_DAY}). No more trades today.",
            steps, bias=bias, price=price,
        )

    # HARD: no flat ADX / mixed structure
    flat, flat_msg, regime = is_flat_or_mixed(df, bias)
    steps["1c_regime"] = regime
    if flat:
        return _hold(
            f"No trade — flat/mixed market. {flat_msg}. Wait for clear trend (ADX≥{ADX_FLAT_MAX:.0f}, bias BULLISH/BEARISH).",
            steps, bias=bias, price=price,
        )

    zones = find_supply_demand_zones(df, atr_val)
    steps["2_supply_demand"] = {
        "demand_count": len(zones["demand"]),
        "supply_count": len(zones["supply"]),
        "nearest_demand": zones["demand"][:3],
        "nearest_supply": zones["supply"][:3],
    }

    pdh, pdl = pdh_pdl(df)
    dsw = swing_flags(df.tail(50))
    sh = dsw.loc[dsw["swing_high"], "high"]
    sl = dsw.loc[dsw["swing_low"], "low"]
    swing_h = float(sh.iloc[-1]) if len(sh) else float(df["high"].tail(40).max())
    swing_l = float(sl.iloc[-1]) if len(sl) else float(df["low"].tail(40).min())
    eqh = equal_pools(sh) if len(sh) else []
    eql = equal_pools(sl) if len(sl) else []
    bsl = sorted(set([pdh, swing_h] + eqh), reverse=True)
    ssl = sorted(set([pdl, swing_l] + eql))
    steps["3_liquidity"] = {
        "pdh": pdh, "pdl": pdl,
        "swing_high": swing_h, "swing_low": swing_l,
        "BSL": bsl[:5], "SSL": ssl[:5],
    }

    sweep = recent_sweep(df, bsl, ssl, atr_val)
    steps["4_sweep"] = {k: v for k, v in (sweep or {}).items() if k != "rel"} if sweep else None

    # HARD: require sweep
    if REQUIRE_SWEEP and not sweep:
        return _hold(
            "No liquidity sweep — gold_smc_sd_liq requires sweep + zone. Wait for BSL/SSL grab.",
            steps, bias=bias, price=price,
        )

    demand_hits = [
        z for z in zones["demand"]
        if price_at_zone(price, z["low"], z["high"], atr_val)
    ]
    supply_hits = [
        z for z in zones["supply"]
        if price_at_zone(price, z["low"], z["high"], atr_val)
    ]
    demand_hits = sorted(demand_hits, key=lambda z: (z["fresh"], z["strength"]), reverse=True)
    supply_hits = sorted(supply_hits, key=lambda z: (z["fresh"], z["strength"]), reverse=True)

    active = None
    direction = None

    # Direction ONLY from sweep + matching zone + clear HTF bias (no NEUTRAL/mixed)
    if sweep and sweep["supports"] == "BUY" and demand_hits and bias == "BULLISH":
        active, direction = demand_hits[0], "BUY"
    elif sweep and sweep["supports"] == "SELL" and supply_hits and bias == "BEARISH":
        active, direction = supply_hits[0], "SELL"
    # HARD: no mixed/neutral structure trades (user rail)

    steps["5_zone_touch"] = active

    # HARD: require zone
    if REQUIRE_ZONE and (not active or not direction):
        near_d = min(zones["demand"], key=lambda z: abs(price - (z["low"] + z["high"]) / 2), default=None)
        near_s = min(zones["supply"], key=lambda z: abs(price - (z["low"] + z["high"]) / 2), default=None)
        msg = (
            f"Need SWEEP + ZONE together. Sweep={bool(sweep)} "
            f"({sweep['side'] if sweep else 'none'}). Price not in matching S/D zone."
        )
        if near_d:
            msg += f" Nearest demand [{near_d['low']:.2f}-{near_d['high']:.2f}]."
        if near_s:
            msg += f" Nearest supply [{near_s['low']:.2f}-{near_s['high']:.2f}]."
        return _hold(msg, steps, bias=bias, price=price)

    # Prefer fresh zones
    if active and not active.get("fresh", True):
        return _hold(
            f"{active['type']} zone already mitigated/tested — skip (fresh zone required).",
            steps, bias=bias, price=price,
        )

    from_end = sweep["bar_iloc_from_end"] if sweep else 8
    disp = displacement(df, from_end, direction, atr_val)
    choch = choch_hint(df, direction)
    sweep_aligned = bool(sweep and sweep["supports"] == direction)
    steps["6_confirmation"] = {
        "displacement": disp,
        "choch": choch,
        "sweep_aligned": sweep_aligned,
    }

    # HARD: sweep must support direction
    if not sweep_aligned:
        return _hold(
            "Sweep not aligned with zone direction — no trade.",
            steps, bias=bias, price=price,
        )

    conf_score = 55.0
    conf_score += 12 if active.get("fresh") else 0
    conf_score += min(12, float(active.get("strength", 1)) * 3)
    conf_score += 10 if bias == ("BULLISH" if direction == "BUY" else "BEARISH") else 0
    conf_score += 15  # required sweep present
    conf_score += 8 if disp else 0
    conf_score += 8 if choch else 0
    conf_score += min(5, float(sweep.get("quality", 0)) * 5)
    conf = min(95.0, conf_score)

    # HARD: confidence ≥ 75
    if conf < MIN_CONFIDENCE:
        return _hold(
            f"Sweep+zone present but conf {conf:.0f} < {MIN_CONFIDENCE:.0f}. "
            f"Need stronger confluence (fresh zone, HTF align, disp/CHoCH).",
            steps, bias=bias, price=price,
        )

    # HARD confirmation
    if REQUIRE_DISP_AND_CHOCH:
        if not disp or not choch:
            return _hold(
                f"Need BOTH displacement AND CHoCH after sweep+zone "
                f"(disp={bool(disp)}, choch={bool(choch)}).",
                steps, bias=bias, price=price,
            )
    elif not disp and not choch:
        return _hold(
            f"Sweep+zone present but no displacement/CHoCH confirmation — skip.",
            steps, bias=bias, price=price,
        )

    if float(sweep.get("quality", 0)) < MIN_SWEEP_QUALITY:
        return _hold(
            f"Sweep quality {sweep.get('quality', 0):.2f} < {MIN_SWEEP_QUALITY} — shallow trap, skip.",
            steps, bias=bias, price=price,
        )
    if float(active.get("strength", 0)) < MIN_ZONE_STRENGTH:
        return _hold(
            f"Zone strength {active.get('strength', 0):.2f} < {MIN_ZONE_STRENGTH} — weak S/D, skip.",
            steps, bias=bias, price=price,
        )

    # Risk model
    z_lo, z_hi = float(active["low"]), float(active["high"])
    buf = max(atr_val * SL_BUF_ATR, 0.05)
    entry = price
    if direction == "BUY":
        sl = min(z_lo, float(sweep["extreme"])) - buf
        risk = entry - sl
        if risk <= 0:
            return _hold("Invalid long risk distance.", steps, bias=bias, price=price)
        tps = [x for x in bsl if x > entry + risk * MIN_RR]
        tp1 = tps[-1] if tps else entry + MIN_RR * risk
        tp2 = tps[0] if len(tps) > 1 else entry + (MIN_RR + 1) * risk
        sup_above = [z for z in zones["supply"] if z["low"] > entry]
        if sup_above:
            sa = min(sup_above, key=lambda z: z["low"])
            if sa["low"] > entry + risk:
                tp1 = min(tp1, sa["low"]) if tp1 > entry else sa["low"]
    else:
        sl = max(z_hi, float(sweep["extreme"])) + buf
        risk = sl - entry
        if risk <= 0:
            return _hold("Invalid short risk distance.", steps, bias=bias, price=price)
        tps = [x for x in ssl if x < entry - risk * MIN_RR]
        tp1 = tps[0] if tps else entry - MIN_RR * risk
        tp2 = tps[-1] if len(tps) > 1 else entry - (MIN_RR + 1) * risk
        dem_below = [z for z in zones["demand"] if z["high"] < entry]
        if dem_below:
            db = max(dem_below, key=lambda z: z["high"])
            if db["high"] < entry - risk:
                tp1 = max(tp1, db["high"]) if tp1 < entry else db["high"]

    rr = abs(tp1 - entry) / max(risk, 1e-9)
    if rr < MIN_RR:
        tp1 = entry + MIN_RR * risk if direction == "BUY" else entry - MIN_RR * risk
        rr = MIN_RR

    steps["7_risk"] = {
        "entry": round(entry, 2), "sl": round(sl, 2),
        "tp1": round(tp1, 2), "tp2": round(tp2, 2),
        "rr": round(rr, 2), "risk_points": round(risk, 2),
        "confidence": round(conf, 1),
    }

    liq_ctx = f"{sweep['side']}_sweep_into_zone"
    reason = (
        f"gold_smc_sd_liq QUALITY: {direction} | HTF {bias} | ADX {regime.get('adx')} | "
        f"SWEEP {sweep['side']}@{sweep['level']:.2f} + {active['type']} "
        f"[{z_lo:.2f}-{z_hi:.2f}] fresh={active.get('fresh')} | conf {conf:.0f}≥{MIN_CONFIDENCE:.0f} | "
        f"day {trades_taken_today}/{MAX_TRADES_PER_DAY} | RR≈{rr:.1f}."
    )

    # bump standalone day counter when this function would take a trade
    # (backtest should pass trades_taken_today and not rely on this alone)
    _DAY_TRADE_COUNT[day_key] = trades_taken_today  # caller increments after fill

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
        zone_type=active["type"],
        zone=(round(z_lo, 2), round(z_hi, 2)),
        liquidity_context=liq_ctx,
        swept_level=round(float(sweep["level"]), 2),
        htf_bias=bias,
        confidence=round(conf, 1),
        reasoning=reason,
    )


def note_trade_taken(day_key: Optional[str] = None) -> int:
    """Call after a fill so standalone day counter increments. Returns new count."""
    if day_key is None:
        day_key = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    _DAY_TRADE_COUNT[day_key] = int(_DAY_TRADE_COUNT.get(day_key, 0)) + 1
    return _DAY_TRADE_COUNT[day_key]


def _hold(msg: str, steps: Dict, bias: str = "NEUTRAL", price: float = 0.0) -> TradeSetup:
    return TradeSetup(
        decision="HOLD", valid=False, step_status=steps,
        entry=round(price, 2), stop_loss=0.0, take_profit_1=0.0, take_profit_2=0.0,
        risk_reward=0.0, direction="NONE", zone_type="NONE", zone=(0.0, 0.0),
        liquidity_context="NONE", swept_level=0.0, htf_bias=bias,
        confidence=30.0, reasoning=msg,
    )


# ── Data ──────────────────────────────────────────────────────────────────

def load_csv(path: str) -> pd.DataFrame:
    return ensure_ohlc(pd.read_csv(path))


def load_mt5(symbol: Optional[str] = None, bars: int = 600):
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
    r5 = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_M5, 0, bars)
    r1 = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_H1, 0, max(200, bars // 4))
    mt5.shutdown()
    if r5 is None or len(r5) == 0:
        raise RuntimeError("No M5 data")
    df5 = pd.DataFrame(r5)
    df5["time"] = pd.to_datetime(df5["time"], unit="s")
    df5 = df5.set_index("time")
    df1 = pd.DataFrame()
    if r1 is not None and len(r1):
        df1 = pd.DataFrame(r1)
        df1["time"] = pd.to_datetime(df1["time"], unit="s")
        df1 = df1.set_index("time")
    return sym, df5, df1


def main():
    ap = argparse.ArgumentParser(description="Gold SMC + Supply/Demand + Liquidity setup")
    ap.add_argument("--csv", default="")
    ap.add_argument("--bars", type=int, default=600)
    ap.add_argument("--symbol", default="")
    args = ap.parse_args()

    print("=" * 62)
    print("XAUUSD · SMC + Supply/Demand + Liquidity")
    print("Video: https://www.youtube.com/shorts/7HD5ZG2MmeQ")
    print("=" * 62)

    htf = None
    if args.csv:
        df = load_csv(args.csv)
        sym = "CSV"
        print(f"CSV {args.csv}: {len(df)} bars")
    else:
        try:
            sym, df, htf = load_mt5(args.symbol or None, args.bars)
            print(f"MT5 {sym} M5={len(df)} H1={len(htf) if len(htf) else 0}")
        except Exception as e:
            print(f"MT5 failed: {e}")
            sys.exit(1)

    setup = run_setup(df, htf if htf is not None and len(htf) else None)
    out = setup.to_dict()
    out["analysis_time_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    out["symbol"] = sym

    print(json.dumps(out, indent=2, default=str))
    print("-" * 62)
    print(f"DECISION: {setup.decision} | conf={setup.confidence} | valid={setup.valid}")
    print(setup.reasoning)

    try:
        path = __file__.replace("gold_smc_sd_liquidity_setup.py", "last_gold_smc_scan.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=2, default=str)
        print(f"Saved: {path}")
    except Exception:
        pass


if __name__ == "__main__":
    main()
