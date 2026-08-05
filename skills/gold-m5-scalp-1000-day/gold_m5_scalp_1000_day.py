"""
Gold M5 Scalping · EMA + MACD + RSI (SimplySafeFx style)
========================================================
From: https://www.youtube.com/shorts/SAp50jYpzg8
Title: Best Gold Scalping Strategy for $1000 a day
Creator: SimplySafeFx

Rules (mechanical) — HARD:
  1. ONLY high-volume sessions: London + New York (UTC). Never Asia/off-session.
  2. NEVER trade sideways / ranging markets (ADX + EMA compression + ATR regime).
  3. EMA 9/21 trend stack + MACD + RSI
  4. Trigger: EMA bounce or fresh EMA cross
  5. SL 1x ATR · TP 1.5–2x ATR

Standalone — does not modify live AURUM bot.

Usage:
  python gold_m5_scalp_1000_day.py
  python gold_m5_scalp_1000_day.py --csv m5.csv
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

import numpy as np
import pandas as pd

SYMBOL_CANDIDATES = ("XAUUSD", "GOLD", "XAUUSDm", "XAUUSD.a")
EMA_FAST, EMA_SLOW, EMA_TREND = 9, 21, 50
MACD_FAST, MACD_SLOW, MACD_SIG = 12, 26, 9
RSI_LEN = 14
ATR_LEN = 14
ADX_LEN = 14
SL_ATR = 1.0
TP1_ATR = 2.0                 # min 1:2 RR target
TP2_ATR = 3.0
MIN_RR = 2.0                  # hard min R:R 1:2
# High-volume gold sessions only (UTC) — NEVER Asia / late NY dead zone
LONDON = (7, 16)       # 07:00–16:00 UTC
NY = (12, 21)          # 12:00–21:00 UTC (NY cash + early afternoon gold vol)
# Sideways filters
ADX_SIDEWAYS_MAX = 22.0       # ADX < 22 = ranging — no trade
EMA_SPREAD_SIDEWAYS = 0.18    # |EMA9-EMA21| / ATR below this = flat stack
ATR_RATIO_MIN = 0.80          # ATR vs 50-bar ATR mean; too quiet = skip
# RSI: skip extremes; tighter band than before
RSI_LONG = (50.0, 65.0)       # no long if overbought or weak momentum
RSI_SHORT = (35.0, 50.0)      # no short if oversold or weak
RSI_EXTREME_HI = 70.0
RSI_EXTREME_LO = 30.0
ALLOW_BOUNCE_ONLY = False     # bounce alone is weak — need cross OR (bounce+strong MACD)
REQUIRE_STRONG_STACK = True   # only STRONG_BULL / STRONG_BEAR (EMA50 aligned)
REQUIRE_CROSS_ONLY = True     # no bounce entries at all
OVERLAP_ONLY = False          # full London/NY (not only overlap) — more signals with cross filter
MIN_CONFIDENCE = 78.0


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
    session: str
    ema_stack: str
    rsi: float
    macd_hist: float
    confidence: float
    reasoning: str
    source: str = "gold_m5_scalp_1000_day"
    video: str = "https://www.youtube.com/shorts/SAp50jYpzg8"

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
        df["time"] = pd.to_datetime(df["time"], errors="coerce", utc=True)
        df = df.set_index("time")
    if isinstance(df.index, pd.DatetimeIndex):
        if df.index.tz is None:
            df.index = df.index.tz_localize("UTC")
        else:
            df.index = df.index.tz_convert("UTC")
    return df


def ema(s: pd.Series, span: int) -> pd.Series:
    return s.ewm(span=span, adjust=False).mean()


def rsi(s: pd.Series, period: int = 14) -> pd.Series:
    d = s.diff()
    gain = d.clip(lower=0).rolling(period).mean()
    loss = (-d.clip(upper=0)).rolling(period).mean()
    rs = gain / loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def macd_hist(s: pd.Series) -> pd.Series:
    ef = ema(s, MACD_FAST)
    es = ema(s, MACD_SLOW)
    line = ef - es
    sig = line.ewm(span=MACD_SIG, adjust=False).mean()
    return line - sig


def atr_series(df: pd.DataFrame, period: int = 14) -> pd.Series:
    h, l, c = df["high"], df["low"], df["close"]
    tr = pd.concat([(h - l), (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    return tr.ewm(span=period, adjust=False).mean()


def session_name(ts: datetime) -> str:
    """London / NY high-volume only. Everything else is OFF_SESSION (incl. Asia)."""
    h = ts.hour
    in_lon = LONDON[0] <= h < LONDON[1]
    in_ny = NY[0] <= h < NY[1]
    if in_lon and in_ny:
        return "LONDON_NY_OVERLAP"
    if in_lon:
        return "LONDON"
    if in_ny:
        return "NEW_YORK"
    return "OFF_SESSION"


def in_high_volume_session(ts: datetime) -> bool:
    """HARD: only London or New York (high volume). Never Asia / off hours."""
    return session_name(ts) != "OFF_SESSION"


def adx_value(df: pd.DataFrame, period: int = ADX_LEN) -> float:
    """Wilder-style simplified ADX (last value)."""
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


def is_sideways_market(
    df: pd.DataFrame,
    e9v: float,
    e21v: float,
    e50v: float,
    atrv: float,
    a: pd.Series,
) -> Tuple[bool, str, Dict[str, Any]]:
    """
    NEVER trade sideways.
    Sideways if ANY of:
      - ADX < 20 (no trend strength)
      - EMA9/21 compressed vs ATR (flat stack)
      - ATR collapsed vs recent average (dead range)
      - EMA9/21/50 tangled (mixed order with tiny spreads)
    """
    adx = adx_value(df, ADX_LEN)
    ema_spread = abs(e9v - e21v) / max(atrv, 1e-9)
    atr_mean = float(a.tail(50).mean()) if len(a) >= 20 else atrv
    atr_ratio = atrv / max(atr_mean, 1e-9)

    # tangled EMAs: not a clean ascending/descending stack
    bull_clean = e9v > e21v > e50v
    bear_clean = e9v < e21v < e50v
    tangled = not (bull_clean or bear_clean)

    reasons = []
    if adx < ADX_SIDEWAYS_MAX:
        reasons.append(f"ADX={adx:.1f}<{ADX_SIDEWAYS_MAX}")
    if ema_spread < EMA_SPREAD_SIDEWAYS:
        reasons.append(f"EMA9-21 compressed ({ema_spread:.2f}×ATR)")
    if atr_ratio < ATR_RATIO_MIN:
        reasons.append(f"ATR quiet ({atr_ratio:.2f}× avg)")
    if tangled and adx < 25:
        reasons.append("EMA stack tangled/mixed")

    # hard block: ADX ranging OR compressed EMAs
    sideways = (adx < ADX_SIDEWAYS_MAX) or (ema_spread < EMA_SPREAD_SIDEWAYS) or (
        atr_ratio < ATR_RATIO_MIN and not (bull_clean or bear_clean)
    )
    detail = {
        "adx": round(adx, 1),
        "ema_spread_atr": round(ema_spread, 3),
        "atr_ratio": round(atr_ratio, 3),
        "bull_clean": bull_clean,
        "bear_clean": bear_clean,
        "sideways": sideways,
        "reasons": reasons,
    }
    msg = "; ".join(reasons) if reasons else "ok"
    return sideways, msg, detail


def run_setup(df: pd.DataFrame, enforce_session: bool = True) -> TradeSetup:
    """
    enforce_session is always treated as True for this skill (London/NY only).
    Kept for API compatibility; Asia/off-session is never allowed.
    """
    enforce_session = True  # HARD RULE — ignore callers that pass False
    df = ensure_ohlc(df)
    if len(df) < 80:
        return _hold("Not enough M5 bars for gold scalp.", {}, 0.0)

    c = df["close"]
    e9 = ema(c, EMA_FAST)
    e21 = ema(c, EMA_SLOW)
    e50 = ema(c, EMA_TREND)
    hist = macd_hist(c)
    r = rsi(c, RSI_LEN)
    a = atr_series(df, ATR_LEN)

    price = float(c.iloc[-1])
    e9v, e21v, e50v = float(e9.iloc[-1]), float(e21.iloc[-1]), float(e50.iloc[-1])
    hv, rv, atrv = float(hist.iloc[-1]), float(r.iloc[-1]), float(a.iloc[-1] or 1.0)
    hv_prev = float(hist.iloc[-2])
    e9_prev, e21_prev = float(e9.iloc[-2]), float(e21.iloc[-2])

    ts = df.index[-1].to_pydatetime()
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    sess = session_name(ts)

    sideways, side_msg, side_detail = is_sideways_market(df, e9v, e21v, e50v, atrv, a)

    steps: Dict[str, Any] = {
        "1_timeframe": "M5",
        "2_session": sess,
        "2b_high_volume_only": "LONDON | NEW_YORK | LONDON_NY_OVERLAP",
        "3_market_regime": side_detail,
        "4_emas": {
            "ema9": round(e9v, 2),
            "ema21": round(e21v, 2),
            "ema50": round(e50v, 2),
            "price": round(price, 2),
        },
        "5_macd_hist": round(hv, 4),
        "6_rsi": round(rv, 1),
        "7_atr": round(atrv, 3),
        "8_trigger": None,
        "9_risk": None,
    }

    # HARD: London / NY only (high volume) — never Asia or off-session
    if not in_high_volume_session(ts):
        return _hold(
            f"OFF_SESSION ({sess}). gold_m5_scalp ONLY London/NY high-volume sessions (UTC "
            f"London {LONDON[0]:02d}:00–{LONDON[1]:02d}:00, NY {NY[0]:02d}:00–{NY[1]:02d}:00). "
            f"Asia/side hours blocked.",
            steps, price, sess=sess, rsi=rv, macd=hv,
        )
    if OVERLAP_ONLY and sess != "LONDON_NY_OVERLAP":
        return _hold(
            f"Session {sess} — gold_m5_scalp quality mode requires LONDON_NY_OVERLAP only "
            f"(UTC {max(LONDON[0], NY[0]):02d}:00–{min(LONDON[1], NY[1]):02d}:00).",
            steps, price, sess=sess, rsi=rv, macd=hv,
        )

    # HARD: never sideways
    if sideways:
        return _hold(
            f"SIDEWAYS market — gold_m5_scalp blocked. {side_msg}. "
            f"Wait for ADX≥{ADX_SIDEWAYS_MAX:.0f} and clear EMA trend stack.",
            steps, price, sess=sess, rsi=rv, macd=hv, stack="SIDEWAYS",
        )

    if atrv < 0.3:
        return _hold("ATR too low — dead gold market, skip scalp.", steps, price, sess=sess, rsi=rv, macd=hv)

    # Stack
    bull_stack = price > e9v >= e21v
    bear_stack = price < e9v <= e21v
    if bull_stack and e21v > e50v:
        stack = "STRONG_BULL"
    elif bull_stack:
        stack = "BULL"
    elif bear_stack and e21v < e50v:
        stack = "STRONG_BEAR"
    elif bear_stack:
        stack = "BEAR"
    else:
        stack = "MIXED"

    # HARD: skip RSI extremes entirely
    if rv >= RSI_EXTREME_HI:
        return _hold(
            f"RSI extreme high ({rv:.0f}≥{RSI_EXTREME_HI:.0f}) — no long chase / no short counter-fade scalp.",
            steps, price, sess=sess, rsi=rv, macd=hv, stack=stack,
        )
    if rv <= RSI_EXTREME_LO:
        return _hold(
            f"RSI extreme low ({rv:.0f}≤{RSI_EXTREME_LO:.0f}) — no short chase / no long counter-fade scalp.",
            steps, price, sess=sess, rsi=rv, macd=hv, stack=stack,
        )

    # Cross / bounce triggers
    cross_up = e9_prev <= e21_prev and e9v > e21v
    cross_dn = e9_prev >= e21_prev and e9v < e21v
    lo = float(df["low"].iloc[-1])
    hi = float(df["high"].iloc[-1])
    cl = price
    op = float(df["open"].iloc[-1])
    bounce_long = lo <= e9v + atrv * 0.12 and cl > e9v and cl > op
    bounce_short = hi >= e9v - atrv * 0.12 and cl < e9v and cl < op
    bounce_long = bounce_long or (lo <= e21v + atrv * 0.15 and cl > e21v and cl > e9v and cl > op)
    bounce_short = bounce_short or (hi >= e21v - atrv * 0.15 and cl < e21v and cl < e9v and cl < op)

    # MACD: require clear side (not loose "or rising")
    macd_bull = hv > 0 and (hv >= hv_prev or hv > atrv * 0.005)
    macd_bear = hv < 0 and (hv <= hv_prev or hv < -atrv * 0.005)

    # Triggers: CROSS only when REQUIRE_CROSS_ONLY
    long_trigger = None
    if cross_up:
        long_trigger = "EMA_CROSS_UP"
    elif (not REQUIRE_CROSS_ONLY) and bounce_long and stack == "STRONG_BULL" and macd_bull:
        long_trigger = "EMA_BOUNCE_STRONG"

    short_trigger = None
    if cross_dn:
        short_trigger = "EMA_CROSS_DOWN"
    elif (not REQUIRE_CROSS_ONLY) and bounce_short and stack == "STRONG_BEAR" and macd_bear:
        short_trigger = "EMA_BOUNCE_STRONG"

    ok_stacks_long = ("STRONG_BULL",) if REQUIRE_STRONG_STACK else ("BULL", "STRONG_BULL")
    ok_stacks_short = ("STRONG_BEAR",) if REQUIRE_STRONG_STACK else ("BEAR", "STRONG_BEAR")
    long_ok = (
        stack in ok_stacks_long
        and macd_bull
        and RSI_LONG[0] <= rv <= RSI_LONG[1]
        and long_trigger is not None
        and (long_trigger.startswith("EMA_CROSS") or not REQUIRE_CROSS_ONLY)
    )
    short_ok = (
        stack in ok_stacks_short
        and macd_bear
        and RSI_SHORT[0] <= rv <= RSI_SHORT[1]
        and short_trigger is not None
        and (short_trigger.startswith("EMA_CROSS") or not REQUIRE_CROSS_ONLY)
    )

    direction = None
    trigger = None
    if long_ok and not short_ok:
        direction, trigger = "BUY", long_trigger
    elif short_ok and not long_ok:
        direction, trigger = "SELL", short_trigger
    elif long_ok and short_ok:
        if stack.startswith("STRONG_BULL") or (hv > 0 and abs(hv) >= abs(hv_prev)):
            direction, trigger = "BUY", long_trigger or "CONFLICT_BULL"
        else:
            direction, trigger = "SELL", short_trigger or "CONFLICT_BEAR"

    steps["8_trigger"] = {
        "direction": direction,
        "type": trigger,
        "stack": stack,
        "bounce_only_allowed": ALLOW_BOUNCE_ONLY,
        "rsi_band_long": RSI_LONG,
        "rsi_band_short": RSI_SHORT,
    }

    if not direction:
        why = []
        if stack == "MIXED":
            why.append("EMA stack mixed")
        if not macd_bull and not macd_bear:
            why.append("MACD not aligned")
        if rv > RSI_LONG[1]:
            why.append(f"RSI too high for long (>{RSI_LONG[1]:.0f})")
        if rv < RSI_SHORT[0]:
            why.append(f"RSI too low for short (<{RSI_SHORT[0]:.0f})")
        if not long_trigger and not short_trigger:
            why.append("need EMA cross (bounce-only blocked unless STRONG+MACD)")
        return _hold(
            "No gold M5 scalp confluence: " + (", ".join(why) if why else "filters not met")
            + f". Stack={stack} RSI={rv:.0f}. London/NY only, RR≥1:2.",
            steps, price, sess=sess, rsi=rv, macd=hv, stack=stack,
        )

    entry = price
    if direction == "BUY":
        sl = entry - SL_ATR * atrv
        # tighten to recent swing low if closer but not too tight
        swing_lo = float(df["low"].iloc[-8:].min())
        if entry - swing_lo < atrv * 1.2 and swing_lo < entry:
            sl = min(sl, swing_lo - atrv * 0.05)
        risk = entry - sl
        tp1 = entry + TP1_ATR * atrv
        tp2 = entry + TP2_ATR * atrv
    else:
        sl = entry + SL_ATR * atrv
        swing_hi = float(df["high"].iloc[-8:].max())
        if swing_hi - entry < atrv * 1.2 and swing_hi > entry:
            sl = max(sl, swing_hi + atrv * 0.05)
        risk = sl - entry
        tp1 = entry - TP1_ATR * atrv
        tp2 = entry - TP2_ATR * atrv

    if risk <= 0:
        return _hold("Invalid risk distance.", steps, price, sess=sess, rsi=rv, macd=hv, stack=stack)

    rr = abs(tp1 - entry) / risk
    if rr < MIN_RR:
        if direction == "BUY":
            tp1 = entry + MIN_RR * risk
            tp2 = entry + (MIN_RR + 0.5) * risk
        else:
            tp1 = entry - MIN_RR * risk
            tp2 = entry - (MIN_RR + 0.5) * risk
        rr = MIN_RR

    steps["9_risk"] = {
        "entry": round(entry, 2),
        "sl": round(sl, 2),
        "tp1": round(tp1, 2),
        "tp2": round(tp2, 2),
        "rr": round(rr, 2),
        "atr": round(atrv, 3),
    }

    conf = 58.0
    conf += 14 if stack.startswith("STRONG") else 0
    conf += 10 if (direction == "BUY" and hv > 0) or (direction == "SELL" and hv < 0) else 0
    conf += 12 if trigger and "CROSS" in trigger else (6 if trigger and "BOUNCE" in trigger else 0)
    conf += 10 if sess == "LONDON_NY_OVERLAP" else 5
    conf += 6 if side_detail.get("adx", 0) >= 25 else 0
    conf = min(92.0, conf)

    if conf < MIN_CONFIDENCE:
        return _hold(
            f"M5 scalp conf {conf:.0f} < {MIN_CONFIDENCE:.0f} — need stronger stack/cross/session.",
            steps, price, sess=sess, rsi=rv, macd=hv, stack=stack,
        )

    reason = (
        f"Gold M5 scalp QUALITY: {direction} | session {sess} | "
        f"ADX={side_detail.get('adx')} | EMA {stack} | MACD {hv:.3f} | RSI {rv:.0f} (no extremes) | "
        f"trigger {trigger}. SL {SL_ATR}×ATR TP≥{MIN_RR}R RR≈{rr:.1f}. "
        f"London/NY only · STRONG stack · bounce reduced."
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
        session=sess,
        ema_stack=stack,
        rsi=round(rv, 1),
        macd_hist=round(hv, 4),
        confidence=round(conf, 1),
        reasoning=reason,
    )


def _hold(
    msg: str,
    steps: Dict,
    price: float,
    sess: str = "OFF_SESSION",
    rsi: float = 50.0,
    macd: float = 0.0,
    stack: str = "MIXED",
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
        session=sess,
        ema_stack=stack,
        rsi=round(rsi, 1),
        macd_hist=round(macd, 4),
        confidence=30.0,
        reasoning=msg,
    )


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
    rates = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_M5, 0, bars)
    mt5.shutdown()
    if rates is None or len(rates) == 0:
        raise RuntimeError("No M5 data")
    df = pd.DataFrame(rates)
    df["time"] = pd.to_datetime(df["time"], unit="s", utc=True)
    df = df.set_index("time")
    return sym, df


def main():
    ap = argparse.ArgumentParser(description="Gold M5 scalp EMA+MACD+RSI")
    ap.add_argument("--csv", default="")
    ap.add_argument("--bars", type=int, default=600)
    ap.add_argument("--symbol", default="")
    args = ap.parse_args()

    print("=" * 62)
    print("GOLD M5 SCALP · London/NY only · no sideways")
    print("Video: https://www.youtube.com/shorts/SAp50jYpzg8")
    print("=" * 62)

    if args.csv:
        df = load_csv(args.csv)
        sym = "CSV"
        print(f"CSV {args.csv}: {len(df)} bars (expect M5)")
    else:
        try:
            sym, df = load_mt5(args.symbol or None, args.bars)
            print(f"MT5 {sym} M5={len(df)}")
        except Exception as e:
            print(f"MT5 failed: {e}")
            sys.exit(1)

    setup = run_setup(df)  # always London/NY + no sideways
    out = setup.to_dict()
    out["analysis_time_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    out["symbol"] = sym

    print(json.dumps(out, indent=2, default=str))
    print("-" * 62)
    print(f"DECISION: {setup.decision} | conf={setup.confidence} | valid={setup.valid}")
    print(setup.reasoning)

    try:
        path = __file__.replace("gold_m5_scalp_1000_day.py", "last_gold_m5_scalp_scan.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(out, f, indent=2, default=str)
        print(f"Saved: {path}")
    except Exception:
        pass


if __name__ == "__main__":
    main()
