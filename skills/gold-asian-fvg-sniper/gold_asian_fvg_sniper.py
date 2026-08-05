"""
Gold Asian Session · FVG Sniper Entry (SMC)
===========================================
From: https://www.youtube.com/shorts/q0oAAQLATNg
Title: Killer strategy for gold Asian session
        #xauusd #fvg #sniperentry #smc

Pipeline:
  1. Asian session range (00:00–07:00 UTC)
  2. Liquidity sweep of Asia H/L or swing
  3. Displacement → Fair Value Gap
  4. Sniper entry on FVG retest (prefer 50%)
  5. SL beyond sweep · TP 1:2–1:3

Standalone — does not modify live AURUM bot.

Usage:
  python gold_asian_fvg_sniper.py
  python gold_asian_fvg_sniper.py --allow-outside-asia
  python gold_asian_fvg_sniper.py --csv m5.csv
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

SYMBOL_CANDIDATES = ("XAUUSD", "GOLD", "XAUUSDm", "XAUUSD.a")
ASIA_START = time(0, 0)   # UTC
ASIA_END = time(7, 0)
MIN_RR = 2.0
TP2_RR = 3.0
SL_BUF_ATR = 0.12
FVG_NEAR_ATR = 0.40          # sniper: tighter to FVG mid
SWEEP_MIN_ATR = 0.18
DISPLACE_BODY_ATR = 0.45
REQUIRE_SWEEP = True         # no FVG-only entries
REQUIRE_IN_ZONE = True       # must be inside FVG (not loose near)
MIN_CONFIDENCE = 78.0
MAX_TRADES_PER_DAY = 2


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
    asian_high: float
    asian_low: float
    fvg_type: str
    fvg_zone: Tuple[float, float]
    sniper_price: float
    sweep_level: float
    confidence: float
    reasoning: str
    source: str = "gold_asian_fvg_sniper"
    video: str = "https://www.youtube.com/shorts/q0oAAQLATNg"

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["fvg_zone"] = list(self.fvg_zone)
        return d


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


def is_asia_hour(ts: datetime) -> bool:
    t = ts.timetz().replace(tzinfo=None) if hasattr(ts, "timetz") else ts.time()
    # 00:00 inclusive to 07:00 exclusive
    return ASIA_START <= t < ASIA_END


def asian_range_for_day(df: pd.DataFrame, day) -> Optional[Dict[str, Any]]:
    """High/low of Asia window for a calendar day (UTC)."""
    start = datetime.combine(day, ASIA_START, tzinfo=timezone.utc)
    end = datetime.combine(day, ASIA_END, tzinfo=timezone.utc)
    sl = df[(df.index >= start) & (df.index < end)]
    if len(sl) < 3:
        return None
    return {
        "day": str(day),
        "start": start,
        "end": end,
        "high": float(sl["high"].max()),
        "low": float(sl["low"].min()),
        "bars": len(sl),
    }


def latest_asian_ranges(df: pd.DataFrame, n_days: int = 3) -> List[Dict[str, Any]]:
    if not isinstance(df.index, pd.DatetimeIndex) or len(df) == 0:
        return []
    now = df.index[-1].to_pydatetime()
    out = []
    for d in range(0, n_days + 2):
        day = (now - timedelta(days=d)).date()
        if day.weekday() >= 5:
            continue
        r = asian_range_for_day(df, day)
        if r:
            out.append(r)
        if len(out) >= n_days:
            break
    return out


def detect_fvgs(df: pd.DataFrame, lookback: int = 40) -> List[Dict[str, Any]]:
    """3-candle FVGs in recent bars. Bullish: c3.low > c1.high. Bearish: c3.high < c1.low."""
    fvgs = []
    start = max(2, len(df) - lookback)
    for i in range(start, len(df)):
        if i < 2:
            continue
        c1 = df.iloc[i - 2]
        c3 = df.iloc[i]
        # middle is displacement candle i-1
        if float(c3["low"]) > float(c1["high"]) + 1e-6:
            mid = df.iloc[i - 1]
            body = abs(float(mid["close"]) - float(mid["open"]))
            fvgs.append({
                "type": "BULLISH_FVG",
                "direction": "BUY",
                "low": float(c1["high"]),
                "high": float(c3["low"]),
                "mid": (float(c1["high"]) + float(c3["low"])) / 2,
                "bar_i": i,
                "time": str(df.index[i]),
                "body": body,
            })
        if float(c3["high"]) < float(c1["low"]) - 1e-6:
            mid = df.iloc[i - 1]
            body = abs(float(mid["close"]) - float(mid["open"]))
            fvgs.append({
                "type": "BEARISH_FVG",
                "direction": "SELL",
                "low": float(c3["high"]),
                "high": float(c1["low"]),
                "mid": (float(c3["high"]) + float(c1["low"])) / 2,
                "bar_i": i,
                "time": str(df.index[i]),
                "body": body,
            })
    return fvgs


def fvg_mitigated(df: pd.DataFrame, fvg: Dict[str, Any]) -> bool:
    """Fully traded through FVG after formation."""
    i = fvg["bar_i"]
    after = df.iloc[i + 1 :]
    if len(after) == 0:
        return False
    if fvg["direction"] == "BUY":
        # mitigated if price trades fully below FVG low
        return bool((after["low"] < fvg["low"]).any() and (after["close"] < fvg["low"]).any())
    return bool((after["high"] > fvg["high"]).any() and (after["close"] > fvg["high"]).any())


def find_sweep(
    df: pd.DataFrame,
    level: float,
    side: str,
    atr_val: float,
    look: int = 20,
) -> Optional[Dict[str, Any]]:
    """
    side SSL: low < level, close > level (wick grab below)
    side BSL: high > level, close < level
    """
    n = len(df)
    start = max(0, n - look)
    best = None
    for i in range(start, n):
        row = df.iloc[i]
        h, l, c = float(row["high"]), float(row["low"]), float(row["close"])
        if side == "SSL":
            if l < level - atr_val * SWEEP_MIN_ATR and c > level:
                depth = level - l
                cand = {"side": "SSL", "level": level, "extreme": l, "bar_i": i, "depth": depth, "supports": "BUY"}
                if best is None or i >= best["bar_i"]:
                    best = cand
        else:
            if h > level + atr_val * SWEEP_MIN_ATR and c < level:
                depth = h - level
                cand = {"side": "BSL", "level": level, "extreme": h, "bar_i": i, "depth": depth, "supports": "SELL"}
                if best is None or i >= best["bar_i"]:
                    best = cand
    return best


def run_setup(df: pd.DataFrame, require_asia: bool = True) -> TradeSetup:
    """
    HARD: only Asia window (00:00–07:00 UTC) when require_asia=True (default).
    Entry only on FVG sniper retest inside Asia so it fires when intended.
    """
    # Force Asia-only by default for quality (callers may pass require_asia=False only for debug)
    df = ensure_ohlc(df)
    if len(df) < 80:
        return _hold("Not enough bars for Asian FVG sniper.", {}, 0.0)

    atr_val = float(atr_series(df).iloc[-1] or 1.0)
    price = float(df["close"].iloc[-1])
    now = df.index[-1].to_pydatetime()
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    in_asia = is_asia_hour(now)

    steps: Dict[str, Any] = {
        "1_session": "ASIA" if in_asia else "OUTSIDE_ASIA",
        "1b_require_asia": require_asia,
        "2_asian_range": None,
        "3_sweep": None,
        "4_fvg": None,
        "5_sniper": None,
        "6_risk": None,
    }

    # HARD: only trade inside Asia window when required
    if require_asia and not in_asia:
        return _hold(
            f"OUTSIDE_ASIA ({now.strftime('%H:%M')} UTC). gold_asian_fvg ONLY fires 00:00–07:00 UTC "
            f"so setups match the Asian session model. Wait for Asia window.",
            steps, price,
        )

    ranges = latest_asian_ranges(df, 3)
    if not ranges:
        return _hold("Could not build Asian session range (need M5 data across 00:00–07:00 UTC).", steps, price)

    asia = ranges[0]
    steps["2_asian_range"] = {
        "day": asia["day"],
        "high": round(asia["high"], 2),
        "low": round(asia["low"], 2),
        "bars": asia["bars"],
        "height": round(asia["high"] - asia["low"], 2),
    }

    # Prefer sweeps of Asia H/L (session model) — not random swings first
    sweep_candidates = []
    for r in ranges[:2]:
        s_lo = find_sweep(df, r["low"], "SSL", atr_val, look=36)
        s_hi = find_sweep(df, r["high"], "BSL", atr_val, look=36)
        if s_lo:
            s_lo["range_day"] = r["day"]
            s_lo["priority"] = 2
            sweep_candidates.append(s_lo)
        if s_hi:
            s_hi["range_day"] = r["day"]
            s_hi["priority"] = 2
            sweep_candidates.append(s_hi)

    # Secondary: swings only if no Asia H/L sweep
    if not sweep_candidates:
        swing_hi = float(df["high"].iloc[-40:-3].max()) if len(df) > 40 else asia["high"]
        swing_lo = float(df["low"].iloc[-40:-3].min()) if len(df) > 40 else asia["low"]
        for lv, side in ((swing_hi, "BSL"), (swing_lo, "SSL")):
            s = find_sweep(df, lv, side, atr_val, look=25)
            if s:
                s["priority"] = 1
                sweep_candidates.append(s)

    sweep = None
    if sweep_candidates:
        sweep_candidates.sort(key=lambda x: (x.get("priority", 0), x["bar_i"]), reverse=True)
        sweep = sweep_candidates[0]
        steps["3_sweep"] = {
            "side": sweep["side"],
            "level": round(sweep["level"], 2),
            "extreme": round(sweep["extreme"], 2),
            "supports": sweep["supports"],
            "bars_ago": len(df) - 1 - sweep["bar_i"],
        }

    fvgs = detect_fvgs(df, lookback=40)
    # keep unmitigated, recent, aligned with sweep — prefer post-sweep FVG
    fresh = []
    for f in reversed(fvgs):
        if fvg_mitigated(df, f):
            continue
        if len(df) - 1 - f["bar_i"] > 28:
            continue
        if f["body"] < atr_val * DISPLACE_BODY_ATR * 0.55:
            continue
        # FVG should form during Asia
        fvg_ts = df.index[f["bar_i"]].to_pydatetime()
        if require_asia and not is_asia_hour(fvg_ts):
            continue
        if sweep and f["bar_i"] < sweep["bar_i"]:
            continue
        if sweep and f["direction"] != sweep["supports"]:
            continue
        fresh.append(f)

    if not fresh and sweep:
        # allow slightly weaker FVG after sweep only
        for f in reversed(fvgs[-10:]):
            if fvg_mitigated(df, f):
                continue
            if f["direction"] != sweep["supports"]:
                continue
            if f["bar_i"] < sweep["bar_i"]:
                continue
            if f["body"] >= atr_val * DISPLACE_BODY_ATR * 0.45:
                fvg_ts = df.index[f["bar_i"]].to_pydatetime()
                if not require_asia or is_asia_hour(fvg_ts):
                    fresh.append(f)
                    break

    if REQUIRE_SWEEP and not sweep:
        return _hold(
            f"Asia range H={asia['high']:.2f} L={asia['low']:.2f}. "
            f"Need Asia H/L liquidity sweep before FVG sniper — no FVG-only entries.",
            steps, price, asia_h=asia["high"], asia_l=asia["low"],
        )

    if not fresh:
        return _hold(
            f"Asia range H={asia['high']:.2f} L={asia['low']:.2f}. "
            f"{'Sweep seen but ' if sweep else ''}no fresh Asia-window FVG for sniper. Wait displacement + gap.",
            steps, price, asia_h=asia["high"], asia_l=asia["low"],
        )

    fvg = fresh[0]
    steps["4_fvg"] = {
        "type": fvg["type"],
        "low": round(fvg["low"], 2),
        "high": round(fvg["high"], 2),
        "mid_50": round(fvg["mid"], 2),
        "bars_ago": len(df) - 1 - fvg["bar_i"],
    }

    direction = fvg["direction"]
    z_lo, z_hi, mid = fvg["low"], fvg["high"], fvg["mid"]
    sniper = mid  # 50% sniper price
    dist = abs(price - mid)
    in_zone = z_lo <= price <= z_hi
    # also accept wick tag of zone this bar
    lo_bar, hi_bar = float(df["low"].iloc[-1]), float(df["high"].iloc[-1])
    tagged = lo_bar <= z_hi and hi_bar >= z_lo
    near = in_zone or (tagged and dist <= atr_val * FVG_NEAR_ATR)

    steps["5_sniper"] = {
        "sniper_50pct": round(sniper, 2),
        "in_zone": in_zone,
        "near": near,
        "distance_atr": round(dist / max(atr_val, 1e-9), 2),
    }

    if REQUIRE_IN_ZONE and not in_zone and not (tagged and dist <= atr_val * FVG_NEAR_ATR):
        return _hold(
            f"{fvg['type']} sniper [{z_lo:.2f}-{z_hi:.2f}] (50%={sniper:.2f}). "
            f"Must be IN zone / tag FVG — no mid-move (price {price:.2f}).",
            steps, price, asia_h=asia["high"], asia_l=asia["low"],
        )

    if not near:
        return _hold(
            f"{fvg['type']} sniper zone [{z_lo:.2f}-{z_hi:.2f}] (50%={sniper:.2f}). "
            f"Price {price:.2f} too far — wait for retest into FVG (sniper entry).",
            steps, price, asia_h=asia["high"], asia_l=asia["low"],
        )

    # Risk
    entry = price
    buf = max(atr_val * SL_BUF_ATR, 0.05)
    if direction == "BUY":
        extreme = float(sweep["extreme"]) if sweep and sweep["supports"] == "BUY" else min(z_lo, float(df["low"].iloc[fvg["bar_i"] - 3 : fvg["bar_i"] + 1].min()) if fvg["bar_i"] >= 3 else z_lo)
        sl = extreme - buf
        risk = entry - sl
        if risk <= 0:
            sl = entry - atr_val * 0.8
            risk = entry - sl
        tp1 = entry + MIN_RR * risk
        tp2 = entry + TP2_RR * risk
        # cap tp2 at asia high if sensible
        if asia["high"] > entry + risk:
            tp2 = max(tp1, min(tp2, asia["high"]))
    else:
        extreme = float(sweep["extreme"]) if sweep and sweep["supports"] == "SELL" else max(z_hi, float(df["high"].iloc[fvg["bar_i"] - 3 : fvg["bar_i"] + 1].max()) if fvg["bar_i"] >= 3 else z_hi)
        sl = extreme + buf
        risk = sl - entry
        if risk <= 0:
            sl = entry + atr_val * 0.8
            risk = sl - entry
        tp1 = entry - MIN_RR * risk
        tp2 = entry - TP2_RR * risk
        if asia["low"] < entry - risk:
            tp2 = min(tp1, max(tp2, asia["low"]))

    rr = abs(tp1 - entry) / max(risk, 1e-9)
    steps["6_risk"] = {
        "entry": round(entry, 2),
        "sl": round(sl, 2),
        "tp1": round(tp1, 2),
        "tp2": round(tp2, 2),
        "rr": round(rr, 2),
        "risk_points": round(risk, 2),
    }

    conf = 58.0
    conf += 14 if sweep and sweep["supports"] == direction else 0
    conf += 12 if in_zone else 4
    conf += 10 if in_asia else 0
    conf += min(10, fvg["body"] / max(atr_val, 1e-9) * 5)
    conf = min(92.0, conf)

    if conf < MIN_CONFIDENCE:
        return _hold(
            f"Asia FVG setup conf {conf:.0f} < {MIN_CONFIDENCE:.0f} — need sweep+zone+body quality.",
            steps, price, asia_h=asia["high"], asia_l=asia["low"],
        )

    reason = (
        f"Gold Asian FVG sniper (ASIA ONLY): H={asia['high']:.2f} L={asia['low']:.2f}. "
        f"{'Sweep ' + sweep['side'] + ' → ' if sweep else ''}"
        f"{fvg['type']} [{z_lo:.2f}-{z_hi:.2f}], sniper 50%={sniper:.2f}. "
        f"{direction} IN zone. SL beyond sweep/FVG, TP 1:2–1:3. RR≈{rr:.1f} conf={conf:.0f}."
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
        asian_high=round(asia["high"], 2),
        asian_low=round(asia["low"], 2),
        fvg_type=fvg["type"],
        fvg_zone=(round(z_lo, 2), round(z_hi, 2)),
        sniper_price=round(sniper, 2),
        sweep_level=round(float(sweep["level"]), 2) if sweep else 0.0,
        confidence=round(conf, 1),
        reasoning=reason,
    )


def _hold(
    msg: str,
    steps: Dict,
    price: float,
    asia_h: float = 0.0,
    asia_l: float = 0.0,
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
        asian_high=round(asia_h, 2),
        asian_low=round(asia_l, 2),
        fvg_type="NONE",
        fvg_zone=(0.0, 0.0),
        sniper_price=0.0,
        sweep_level=0.0,
        confidence=30.0,
        reasoning=msg,
    )


def load_csv(path: str) -> pd.DataFrame:
    return ensure_ohlc(pd.read_csv(path))


def load_mt5(symbol: Optional[str] = None, bars: int = 500):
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
    # M5: good for Asian FVG sniper
    rates = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_M5, 0, bars)
    mt5.shutdown()
    if rates is None or len(rates) == 0:
        raise RuntimeError("No M5 data")
    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df["time"], unit="s", utc=True)
    df = df.set_index("time")
    return sym, df


def main():
    ap = argparse.ArgumentParser(description="Gold Asian session FVG sniper")
    ap.add_argument("--csv", default="")
    ap.add_argument("--bars", type=int, default=500)
    ap.add_argument("--symbol", default="")
    ap.add_argument("--allow-outside-asia", action="store_true")
    args = ap.parse_args()

    print("=" * 62)
    print("GOLD ASIAN SESSION · FVG SNIPER (SMC)")
    print("Video: https://www.youtube.com/shorts/q0oAAQLATNg")
    print("=" * 62)

    if args.csv:
        df = load_csv(args.csv)
        sym = "CSV"
        print(f"CSV {args.csv}: {len(df)} bars")
    else:
        try:
            sym, df = load_mt5(args.symbol or None, args.bars)
            print(f"MT5 {sym} M5={len(df)}")
        except Exception as e:
            print(f"MT5 failed: {e}")
            sys.exit(1)

    setup = run_setup(df, require_asia=not args.allow_outside_asia)
    out = setup.to_dict()
    out["analysis_time_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    out["symbol"] = sym

    print(json.dumps(out, indent=2, default=str))
    print("-" * 62)
    print(f"DECISION: {setup.decision} | conf={setup.confidence} | valid={setup.valid}")
    print(setup.reasoning)

    try:
        path = __file__.replace("gold_asian_fvg_sniper.py", "last_gold_asian_fvg_scan.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=2, default=str)
        print(f"Saved: {path}")
    except Exception:
        pass


if __name__ == "__main__":
    main()
