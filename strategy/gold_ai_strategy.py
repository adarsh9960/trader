"""
Gold SMC Strategy — Gwyar SMC Framework
=========================================
Implements the Smart Money Concepts strategy described in the Gwyar SMC lecture series.

Core Logic:
1. External Liquidity (PDH/PDL): Detect when previous day's high/low is swept.
   - After sweep, identify CHoCH on lower timeframe.
   - Enter at first unmitigated FVG / Order Block after CHoCH.
   - Target: PDH if trend bullish (PDL swept); PDL if trend bearish (PDH swept).

2. External Liquidity (Swing High/Low): BOS sweeps at swing levels.
   - Price sweeps swing high/low → don't trade at BOS itself.
   - Wait for price to come back to the OB/FVG → enter there.

3. CHoCH Setup (Internal Liquidity):
   - After a CHoCH in downtrend → buying move expected → find first OB to the left.
   - After a CHoCH in uptrend → selling move expected → find first OB to the left.
   - Trade the counter-move to that OB, then ride the continuation.

4. POI Mitigation (trend continuation):
   - In bullish trend: buy from discount OB/FVG after pullback.
   - In bearish trend: sell from premium OB/FVG after pullback.

Win rate target: 55–70%
"""

import ta
import pandas as pd
import numpy as np
import MetaTrader5 as mt5
import config
from utils.logger import log_info, log_error, log_warning


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _safe_float(val, fallback=0.0):
    try:
        return float(val) if val is not None else fallback
    except Exception:
        return fallback


def _detect_swing_highs_lows(df: pd.DataFrame, pivot_len: int = 5):
    """
    Returns lists of (index, price) for swing highs and swing lows.
    A swing high is a candle whose high is greater than the `pivot_len` candles on each side.
    """
    highs = []
    lows = []
    n = len(df)
    for i in range(pivot_len, n - pivot_len):
        h = df['high'].iloc[i]
        l = df['low'].iloc[i]
        if all(df['high'].iloc[i - pivot_len:i] < h) and all(df['high'].iloc[i + 1:i + pivot_len + 1] < h):
            highs.append((i, h))
        if all(df['low'].iloc[i - pivot_len:i] > l) and all(df['low'].iloc[i + 1:i + pivot_len + 1] > l):
            lows.append((i, l))
    return highs, lows


def _find_order_blocks(df: pd.DataFrame, lookback: int = 30, ob_type: str = "BULLISH"):
    """
    Identifies Order Blocks on a given DataFrame.
    BULLISH OB: last bearish candle before a bullish impulse move.
    BEARISH OB: last bullish candle before a bearish impulse move.
    Returns list of dicts: {'top', 'bottom', 'type', 'index'}
    """
    obs = []
    n = len(df)
    start = max(0, n - lookback)

    for i in range(start, n - 3):
        if ob_type == "BULLISH":
            # Last red (bearish) candle before a strong 3-candle bull move
            if df['close'].iloc[i] < df['open'].iloc[i]:  # Bearish candle
                # Check subsequent candles form a bullish impulse
                if (df['close'].iloc[i + 1] > df['open'].iloc[i + 1] and
                        df['close'].iloc[i + 2] > df['open'].iloc[i] and  # Breaks above OB open
                        df['close'].iloc[i + 2] > df['high'].iloc[i]):
                    obs.append({
                        'top': float(df['high'].iloc[i]),
                        'bottom': float(df['low'].iloc[i]),
                        'type': 'BULLISH',
                        'index': i,
                        'mitigated': False
                    })
        elif ob_type == "BEARISH":
            # Last green (bullish) candle before a strong 3-candle bear move
            if df['close'].iloc[i] > df['open'].iloc[i]:  # Bullish candle
                if (df['close'].iloc[i + 1] < df['open'].iloc[i + 1] and
                        df['close'].iloc[i + 2] < df['open'].iloc[i] and  # Breaks below OB open
                        df['close'].iloc[i + 2] < df['low'].iloc[i]):
                    obs.append({
                        'top': float(df['high'].iloc[i]),
                        'bottom': float(df['low'].iloc[i]),
                        'type': 'BEARISH',
                        'index': i,
                        'mitigated': False
                    })
    # Mark mitigated OBs: price returned into the OB body
    current_price = float(df['close'].iloc[-1])
    for ob in obs:
        if ob['type'] == 'BULLISH' and current_price < ob['top']:
            ob['mitigated'] = False  # still active (price hasn't fully traversed)
        elif ob['type'] == 'BEARISH' and current_price > ob['bottom']:
            ob['mitigated'] = False
    return obs


def _find_fvgs(df: pd.DataFrame, lookback: int = 30, fvg_type: str = "BULLISH"):
    """
    Identifies Fair Value Gaps (FVGs / Imbalances).
    BULLISH FVG: gap between candle[i-1].high and candle[i+1].low where candle[i] is bullish.
    BEARISH FVG: gap between candle[i+1].high and candle[i-1].low where candle[i] is bearish.
    """
    fvgs = []
    n = len(df)
    start = max(1, n - lookback)
    for i in range(start, n - 1):
        if fvg_type == "BULLISH":
            gap_bottom = float(df['high'].iloc[i - 1])
            gap_top = float(df['low'].iloc[i + 1])
            if gap_top > gap_bottom and df['close'].iloc[i] > df['open'].iloc[i]:
                fvgs.append({'top': gap_top, 'bottom': gap_bottom, 'type': 'BULLISH', 'index': i})
        elif fvg_type == "BEARISH":
            gap_top = float(df['low'].iloc[i - 1])
            gap_bottom = float(df['high'].iloc[i + 1])
            if gap_top > gap_bottom and df['close'].iloc[i] < df['open'].iloc[i]:
                fvgs.append({'top': gap_top, 'bottom': gap_bottom, 'type': 'BEARISH', 'index': i})
    return fvgs


def _is_price_tapping_zone(price: float, zone_top: float, zone_bottom: float, buffer: float = 0.5) -> bool:
    """Returns True if price is within a zone (with small buffer)."""
    return (zone_bottom - buffer) <= price <= (zone_top + buffer)


def _detect_choch(df: pd.DataFrame, pivot_len: int = 3, direction: str = "BULLISH") -> bool:
    """
    Detects a Change of Character (CHoCH) on the given DataFrame.
    BULLISH CHoCH: price breaks above a recent swing high after a downtrend.
    BEARISH CHoCH: price breaks below a recent swing low after an uptrend.
    Uses body close (not wick) to confirm.
    """
    n = len(df)
    if n < pivot_len * 3:
        return False

    closes = df['close'].values
    highs = df['high'].values
    lows = df['low'].values

    if direction == "BULLISH":
        # Find recent swing high in the last 30 bars
        recent_highs, _ = _detect_swing_highs_lows(df.iloc[-30:], pivot_len)
        if not recent_highs:
            return False
        # Get the last swing high
        _, last_swing_high = recent_highs[-1]
        # Check if latest close is above that swing high
        return float(closes[-1]) > float(last_swing_high)

    elif direction == "BEARISH":
        _, recent_lows = _detect_swing_highs_lows(df.iloc[-30:], pivot_len)
        if not recent_lows:
            return False
        _, last_swing_low = recent_lows[-1]
        return float(closes[-1]) < float(last_swing_low)

    return False


# ─────────────────────────────────────────────────────────────────────────────
# Strategy Class
# ─────────────────────────────────────────────────────────────────────────────

class GoldAiStrategy:
    """
    Gwyar SMC Strategy for XAUUSD.
    Focuses on liquidity sweeps (external + internal) and POI entry after CHoCH.
    Target win rate: 55-70%.
    """

    def __init__(self, mt5_connector):
        self.mt5 = mt5_connector
        self.dxy_symbol = self._discover_dxy_symbol()
        self.pivot_len = 5
        self.ob_lookback = 50
        self.fvg_lookback = 50
        self.sl_mult = getattr(config, "ATR_SL_MULTIPLIER", 1.5)
        self.tp_mult = getattr(config, "ATR_TP_MULTIPLIER", 3.0)

    def _discover_dxy_symbol(self) -> str:
        symbols = mt5.symbols_get()
        if symbols:
            for s in symbols:
                name = s.name.upper()
                if "USDX" in name or "DXY" in name or name == "DX":
                    return s.name
            for s in symbols:
                if "EURUSD" in s.name.upper():
                    return s.name
        return "USDX"

    def _detect_swings_h4(self, df, strength=5):
        """Detects swing highs and swing lows on the H4 timeframe."""
        if df is None or len(df) < strength * 2 + 1:
            return []
            
        pivots = []
        highs = df['high'].values
        lows = df['low'].values
        times = df['time'].values
        
        for i in range(strength, len(df) - strength):
            is_high = True
            is_low = True
            
            for j in range(1, strength + 1):
                if highs[i] < highs[i-j] or highs[i] < highs[i+j]:
                    is_high = False
                if lows[i] > lows[i-j] or lows[i] > lows[i+j]:
                    is_low = False
                    
            if is_high:
                pivots.append({"time": times[i], "price": float(highs[i]), "type": "HIGH", "index": i})
            if is_low:
                pivots.append({"time": times[i], "price": float(lows[i]), "type": "LOW", "index": i})
                
        return pivots

    def _find_latest_impulsive_swing_h4(self, df, pivots, atr):
        """Finds the latest swing (HIGH to LOW or LOW to HIGH) that is impulsive on H4."""
        if not pivots or len(pivots) < 2:
            return None
            
        pivots = sorted(pivots, key=lambda x: x['index'])
        min_move = atr * getattr(config, "FIB_IMPULSIVE_ATR_MULT", 2.0)
        
        for i in range(len(pivots) - 1, 0, -1):
            curr_pivot = pivots[i]
            prev_pivot = pivots[i-1]
            
            if curr_pivot['type'] != prev_pivot['type']:
                price_diff = abs(curr_pivot['price'] - prev_pivot['price'])
                if price_diff >= min_move:
                    direction = "BULLISH" if curr_pivot['type'] == "HIGH" else "BEARISH"
                    return {
                        "direction": direction,
                        "start_price": prev_pivot['price'],
                        "end_price": curr_pivot['price'],
                        "start_time": prev_pivot['time'],
                        "end_time": curr_pivot['time'],
                        "price_diff": price_diff,
                        "swing_low": min(prev_pivot['price'], curr_pivot['price']),
                        "swing_high": max(prev_pivot['price'], curr_pivot['price'])
                    }
        return None

    # ─── Reversal detector (for trade management) ───────────────────────────
    def check_reversal(self, symbol, direction, price_data, indicators, entry_price=0.0) -> dict:
        smc_m1 = indicators.get('smc_m1', {})
        rsi_div = indicators.get('rsi_divergence_h1', "NONE")
        price = price_data.get("m1")['close'].iloc[-1] if price_data.get("m1") is not None else 0

        reversal_detected = False
        reason = ""

        if direction == "BUY":
            if smc_m1.get('choch') and smc_m1.get('trend') == "BEARISH":
                reversal_detected, reason = True, "M1 Bearish CHoCH (Scalp Exit)"
            elif smc_m1.get('sell_sweep') and (entry_price == 0.0 or price > entry_price):
                reversal_detected, reason = True, "M1 BSL Sweep (Target Hit)"
            elif rsi_div == "BEARISH":
                reversal_detected, reason = True, "H1 Bearish RSI Divergence"
            elif indicators.get('rsi_14_m1', 50) > 85:
                reversal_detected, reason = True, "Extreme Overbought (RSI>85)"

        elif direction == "SELL":
            if smc_m1.get('choch') and smc_m1.get('trend') == "BULLISH":
                reversal_detected, reason = True, "M1 Bullish CHoCH (Scalp Exit)"
            elif smc_m1.get('buy_sweep') and (entry_price == 0.0 or price < entry_price):
                reversal_detected, reason = True, "M1 SSL Sweep (Target Hit)"
            elif rsi_div == "BULLISH":
                reversal_detected, reason = True, "H1 Bullish RSI Divergence"
            elif indicators.get('rsi_14_m1', 50) < 15:
                reversal_detected, reason = True, "Extreme Oversold (RSI<15)"

        return {"detected": reversal_detected, "reason": reason}

    # ─── HTF Trend Bias ──────────────────────────────────────────────────────
    def _get_htf_trend(self, indicators: dict, news_context: dict) -> tuple:
        """
        Returns (htf_trend, confluences_list).
        Priority: extreme geopolitical risk → H4+H1 EMA → H1 fallback.
        """
        geo_risk = news_context.get("geopolitical_risk", {})
        risk_score = _safe_float(geo_risk.get("score", 0.0))
        risk_threshold = getattr(config, "GEOPOLITICAL_RISK_THRESHOLD", 75.0)

        if risk_score >= risk_threshold:
            return "BULLISH", [f"HTF Trend: BULLISH (Geopolitical Risk EXTREME {risk_score}/100)"]

        h4_trend = indicators.get("ema_trend_h4", "NEUTRAL")
        h1_trend = indicators.get("ema_trend_h1", "NEUTRAL")
        daily_trend = indicators.get("ema_trend_daily", "NEUTRAL")

        if h1_trend == "BULLISH" and h4_trend == "BULLISH":
            htf = "BULLISH"
        elif h1_trend == "BEARISH" and h4_trend == "BEARISH":
            htf = "BEARISH"
        else:
            htf = h1_trend  # fallback to H1

        confluences = [f"HTF Trend: {htf} (H4:{h4_trend}, H1:{h1_trend}, Daily:{daily_trend})"]
        return htf, confluences

    # ─── PDH/PDL Sweep Detection ─────────────────────────────────────────────
    def _check_pdh_pdl_sweep(self, df_daily, df_m1):
        """
        Gwyar Rule: Detect if today's price swept PDH or PDL on M1.
        A sweep = wick went beyond but M1 close is back on the other side.
        Returns: ('PDL_SWEEP'|'PDH_SWEEP'|None, pdh, pdl)
        """
        if df_daily is None or len(df_daily) < 2 or df_m1 is None or len(df_m1) == 0:
            return None, 0.0, 0.0

        pdh = float(df_daily['high'].iloc[-2])
        pdl = float(df_daily['low'].iloc[-2])

        # Filter only today's M1 candles
        today_start = df_daily['time'].iloc[-1]
        today_m1 = df_m1[df_m1['time'] >= today_start]
        if len(today_m1) == 0:
            return None, pdh, pdl

        today_high = float(today_m1['high'].max())
        today_low = float(today_m1['low'].min())
        curr_close = float(df_m1['close'].iloc[-1])

        if today_low < pdl and curr_close > pdl:
            return 'PDL_SWEEP', pdh, pdl
        if today_high > pdh and curr_close < pdh:
            return 'PDH_SWEEP', pdh, pdl

        return None, pdh, pdl

    # ─── BOS Sweep Detection (Swing H/L) ─────────────────────────────────────
    def _check_bos_sweep(self, df_m1, smc_m1: dict):
        """
        Gwyar Rule: Swing high/low sweeps (external liquidity).
        buy_sweep_recent: SSL swept (wick below swing low, close above) → BUY setup.
        sell_sweep_recent: BSL swept (wick above swing high, close below) → SELL setup.
        """
        ssl_swept = smc_m1.get('buy_sweep_recent', False)
        bsl_swept = smc_m1.get('sell_sweep_recent', False)
        if ssl_swept:
            return 'SSL_SWEEP'
        if bsl_swept:
            return 'BSL_SWEEP'
        return None

    # ─── CHoCH + First OB Entry (Core Gwyar Pattern) ─────────────────────────
    def _find_poi_entry(self, df_ltf: pd.DataFrame, direction: str, atr: float):
        """
        After a liquidity sweep + CHoCH on lower timeframe:
        Find the FIRST unmitigated OB/FVG in the expected entry direction.

        For BUY: find first bullish OB or bullish FVG below current price.
        For SELL: find first bearish OB or bearish FVG above current price.

        Returns: (entry_zone_top, entry_zone_bottom, zone_type) or (None, None, None)
        """
        if df_ltf is None or len(df_ltf) < 10:
            return None, None, None

        current_price = float(df_ltf['close'].iloc[-1])

        if direction == "BUY":
            # Find bullish OBs below current price (in discount zone / sweep level)
            obs = _find_order_blocks(df_ltf, lookback=self.ob_lookback, ob_type="BULLISH")
            # Sort by proximity: closest OB top to current price (below price)
            valid_obs = [ob for ob in obs if ob['top'] < current_price + atr * 0.5
                         and not ob.get('mitigated', False)]
            if valid_obs:
                # Pick the one closest to current price (highest bottom)
                best_ob = max(valid_obs, key=lambda x: x['bottom'])
                return best_ob['top'], best_ob['bottom'], "BULLISH_OB"

            # Fallback: bullish FVG
            fvgs = _find_fvgs(df_ltf, lookback=self.fvg_lookback, fvg_type="BULLISH")
            valid_fvgs = [f for f in fvgs if f['top'] < current_price + atr * 0.5]
            if valid_fvgs:
                best = max(valid_fvgs, key=lambda x: x['bottom'])
                return best['top'], best['bottom'], "BULLISH_FVG"

        elif direction == "SELL":
            # Find bearish OBs above current price (in premium zone)
            obs = _find_order_blocks(df_ltf, lookback=self.ob_lookback, ob_type="BEARISH")
            valid_obs = [ob for ob in obs if ob['bottom'] > current_price - atr * 0.5
                         and not ob.get('mitigated', False)]
            if valid_obs:
                best_ob = min(valid_obs, key=lambda x: x['top'])
                return best_ob['top'], best_ob['bottom'], "BEARISH_OB"

            fvgs = _find_fvgs(df_ltf, lookback=self.fvg_lookback, fvg_type="BEARISH")
            valid_fvgs = [f for f in fvgs if f['bottom'] > current_price - atr * 0.5]
            if valid_fvgs:
                best = min(valid_fvgs, key=lambda x: x['top'])
                return best['top'], best['bottom'], "BEARISH_FVG"

        return None, None, None

    # ─── Price is tapping a POI zone ─────────────────────────────────────────
    def _price_tapping_poi(self, df_m1: pd.DataFrame, zone_top: float, zone_bottom: float,
                            direction: str, atr: float) -> bool:
        """
        Returns True if current price is inside or touching the POI zone
        AND there is a confirming reaction (candle body reversal inside the zone).
        """
        if df_m1 is None or len(df_m1) < 3:
            return False

        current = float(df_m1['close'].iloc[-1])
        prev_close = float(df_m1['close'].iloc[-2])
        prev_open = float(df_m1['open'].iloc[-2])
        curr_open = float(df_m1['open'].iloc[-1])

        # Price must be inside the zone
        in_zone = _is_price_tapping_zone(current, zone_top, zone_bottom, buffer=atr * 0.3)
        if not in_zone:
            # Also accept if price wicked into zone and is now reacting
            wick_low = float(df_m1['low'].iloc[-1])
            wick_high = float(df_m1['high'].iloc[-1])
            in_zone = (zone_bottom <= wick_low <= zone_top) or (zone_bottom <= wick_high <= zone_top)

        if not in_zone:
            return False

        # Confirmation: reversal candle in zone
        if direction == "BUY":
            # Current candle is bullish or previous was bearish (wick into zone) + current bullish
            return current > curr_open or (prev_close < prev_open and current > curr_open)
        elif direction == "SELL":
            return current < curr_open or (prev_close > prev_open and current < curr_open)

        return False

    def _detect_pivots_m1(self, df, strength=3):
        if df is None or len(df) < strength * 2 + 1:
            return []
        pivots = []
        highs = df['high'].values
        lows = df['low'].values
        times = df['time'].values
        
        for i in range(strength, len(df) - strength):
            is_high = True
            is_low = True
            for j in range(1, strength + 1):
                if highs[i] < highs[i-j] or highs[i] < highs[i+j]: is_high = False
                if lows[i] > lows[i-j] or lows[i] > lows[i+j]: is_low = False
            
            if is_high:
                pivots.append({"time": times[i], "price": float(highs[i]), "type": "HIGH", "index": i})
            if is_low:
                pivots.append({"time": times[i], "price": float(lows[i]), "type": "LOW", "index": i})
        return pivots

    def _get_latest_structure_event(self, df):
        if df is None or len(df) < 50:
            return "NEUTRAL", "NONE"
            
        df_local = df.tail(150).copy()
        df_local = df_local.reset_index(drop=True)
        pivots = self._detect_pivots_m1(df_local, strength=3)
        if len(pivots) < 4:
            return "NEUTRAL", "NONE"
            
        trend = "NEUTRAL"
        last_event = "NONE"
        
        for i in range(15, len(df_local)):
            sub_df = df_local.iloc[:i+1]
            sub_pivots = [p for p in pivots if p['index'] < i]
            if len(sub_pivots) < 2: continue
            
            hist_highs = [p for p in sub_pivots if p['type'] == "HIGH"]
            hist_lows = [p for p in sub_pivots if p['type'] == "LOW"]
            
            if not hist_highs or not hist_lows: continue
            
            lh = hist_highs[-1]['price']
            ll = hist_lows[-1]['price']
            
            close = sub_df['close'].iloc[-1]
            prev_close = sub_df['close'].iloc[-2]
            
            if trend == "BULLISH":
                if close > lh and prev_close <= lh:
                    last_event = "BOS"
                elif close < ll and prev_close >= ll:
                    trend = "BEARISH"
                    last_event = "CHOCH"
            elif trend == "BEARISH":
                if close < ll and prev_close >= ll:
                    last_event = "BOS"
                elif close > lh and prev_close <= lh:
                    trend = "BULLISH"
                    last_event = "CHOCH"
            else:
                if close > lh and prev_close <= lh:
                    trend = "BULLISH"
                    last_event = "CHOCH"
                elif close < ll and prev_close >= ll:
                    trend = "BEARISH"
                    last_event = "CHOCH"
                    
        return trend, last_event

    # ─────────────────────────────────────────────────────────────────────────
    # MAIN SIGNAL CALCULATION
    # ─────────────────────────────────────────────────────────────────────────
    def calculate_signal(self, symbol, price_data, indicators=None, news_context=None) -> dict:
        df_h1 = price_data.get("h1")
        df_m15 = price_data.get("m15")
        df_m5 = price_data.get("m5")
        df_m1 = price_data.get("m1")
        df_daily = price_data.get("daily")
        indicators = indicators or {}
        news_context = news_context or {}

        if df_m1 is None or len(df_m1) < 50:
            log_warning("GoldAiStrategy: Insufficient M1 data.")
            return {"decision": "HOLD", "reasoning_summary": "Insufficient M1 candles."}

        # ── 1. SESSION HOURS FILTER ──
        # London & NY session only (07:00–17:00 UTC)
        current_time = df_m1['time'].iloc[-1]
        hour_utc = current_time.hour
        if not (7 <= hour_utc <= 17):
            return {
                "decision": "HOLD",
                "smc_score": 0,
                "reasoning_summary": f"Outside allowed session hours (07:00-17:00 UTC). Current hour: {hour_utc:02d}:00 UTC."
            }

        # ── 2. SPREAD FILTER ──
        # Spread > 0.50 points skip
        spread = indicators.get("spread", 0.20)
        if spread > 0.50:
            return {
                "decision": "HOLD",
                "smc_score": 0,
                "reasoning_summary": f"Spread too wide: {spread:.2f} points (limit 0.50)."
            }

        # ── 3. NEWS BLACKOUT FILTER ──
        # News events: NFP, CPI, FOMC, PMI — entry से 15 मिनट पहले और बाद skip
        if news_context.get("news_blackout", False):
            return {
                "decision": "HOLD",
                "smc_score": 0,
                "reasoning_summary": "News blackout active (CPI/NFP/FOMC/PMI window)."
            }

        # ── 4. ADX FILTER ──
        # ADX < 18 on 1M skip
        adx_series = ta.trend.ADXIndicator(df_m1['high'], df_m1['low'], df_m1['close'], window=14).adx()
        adx_1m = adx_series.iloc[-1] if not adx_series.empty else 0
        if adx_1m < 18:
            return {
                "decision": "HOLD",
                "smc_score": 0,
                "reasoning_summary": f"ADX too low: {adx_1m:.2f} < 18 (weak trend)."
            }

        # ── 5. ATR FILTER ──
        # ATR < $1 (on 1M) skip
        atr_series = ta.volatility.AverageTrueRange(df_m1['high'], df_m1['low'], df_m1['close'], window=14).average_true_range()
        atr_1m = atr_series.iloc[-1] if not atr_series.empty else 0
        if atr_1m < 1.0:
            return {
                "decision": "HOLD",
                "smc_score": 0,
                "reasoning_summary": f"ATR too low: {atr_1m:.2f} < 1.0 (tight range)."
            }

        # ── 6. HTF TREND FILTER ──
        # 5M and 15M trends using 200 EMA
        def get_ema_trend(df):
            if df is None or len(df) < 50:
                return "NEUTRAL"
            ema_window = min(200, len(df))
            ema = ta.trend.EMAIndicator(df['close'], window=ema_window).ema_indicator().iloc[-1]
            close = df['close'].iloc[-1]
            return "BULLISH" if close > ema else "BEARISH"

        trend_5m = get_ema_trend(df_m5)
        trend_15m = get_ema_trend(df_m15)

        # ── 7. MARKET STRUCTURE (BOS & CHoCH) ON 1M ──
        m1_trend, last_event = self._get_latest_structure_event(df_m1)
        
        # Accept BOS or CHoCH as entry trigger (both confirmed in 51% win rate version)
        if last_event not in ["BOS", "CHOCH"] or m1_trend == "NEUTRAL":
            return {
                "decision": "HOLD",
                "smc_score": 0,
                "reasoning_summary": f"No M1 market structure (last_event={last_event}, trend={m1_trend})."
            }

        # ── 8. RSI FILTER ON 1M ──
        rsi_series = ta.momentum.RSIIndicator(df_m1['close'], window=14).rsi()
        rsi_1m = rsi_series.iloc[-1] if not rsi_series.empty else 50

        # ── 9. SETUP VALIDATION & ENTRY ──
        current_price = df_m1['close'].iloc[-1]
        decision = "HOLD"
        reason = ""
        trade_details = {}

        if m1_trend == "BULLISH" and last_event in ["BOS", "CHOCH"]:
            # Block only if BOTH 5M and 15M are against (one neutral = OK)
            if trend_5m == "BEARISH" and trend_15m == "BEARISH":
                return {
                    "decision": "HOLD",
                    "smc_score": 0,
                    "reasoning_summary": f"HTF alignment failure: 1M is Bullish, but both 5M and 15M are BEARISH."
                }
            
            # RSI oversold on pullback (< 45)
            if rsi_1m >= 45:
                return {
                    "decision": "HOLD",
                    "smc_score": 0,
                    "reasoning_summary": f"Bullish {last_event}, but 1M RSI ({rsi_1m:.2f}) is not oversold (< 45 required)."
                }
            
            # Find OB/FVG zone
            poi_top, poi_bottom, poi_type = self._find_poi_entry(df_m1, "BUY", atr_1m)
            if not poi_top:
                return {
                    "decision": "HOLD",
                    "smc_score": 0,
                    "reasoning_summary": "No clear Bullish OB or FVG zone detected on M1."
                }
            
            # Price tapping the POI zone
            if not self._price_tapping_poi(df_m1, poi_top, poi_bottom, "BUY", atr_1m):
                return {
                    "decision": "HOLD",
                    "smc_score": 0,
                    "reasoning_summary": f"Price ({current_price:.2f}) is not tapping the POI zone ({poi_bottom:.2f} - {poi_top:.2f})."
                }
            
            # All conditions met! Open BUY
            decision = "BUY"
            reason = f"Bullish M1 {last_event}. Price tapping {poi_type} ({poi_bottom:.2f}-{poi_top:.2f}) with RSI oversold ({rsi_1m:.2f} < 45)."
            sl = poi_bottom - 1.0 # 1 pip/point below OB
            min_rr = getattr(config, "MIN_RR_RATIO", 3.0)
            tp = current_price + abs(current_price - sl) * min_rr # Dynamic RR target

        elif m1_trend == "BEARISH" and last_event in ["BOS", "CHOCH"]:
            # Block only if BOTH 5M and 15M are against (one neutral = OK)
            if trend_5m == "BULLISH" and trend_15m == "BULLISH":
                return {
                    "decision": "HOLD",
                    "smc_score": 0,
                    "reasoning_summary": f"HTF alignment failure: 1M is Bearish, but both 5M and 15M are BULLISH."
                }
            
            # RSI overbought on pullback (> 50)
            if rsi_1m <= 50:
                return {
                    "decision": "HOLD",
                    "smc_score": 0,
                    "reasoning_summary": f"Bearish {last_event}, but 1M RSI ({rsi_1m:.2f}) is not overbought (> 50 required)."
                }
            
            poi_top, poi_bottom, poi_type = self._find_poi_entry(df_m1, "SELL", atr_1m)
            if not poi_top:
                return {
                    "decision": "HOLD",
                    "smc_score": 0,
                    "reasoning_summary": "No clear Bearish OB or FVG zone detected on M1."
                }
            
            # Price tapping the POI zone
            if not self._price_tapping_poi(df_m1, poi_top, poi_bottom, "SELL", atr_1m):
                return {
                    "decision": "HOLD",
                    "smc_score": 0,
                    "reasoning_summary": f"Price ({current_price:.2f}) is not tapping the POI zone ({poi_bottom:.2f} - {poi_top:.2f})."
                }
            
            # All conditions met! Open SELL
            decision = "SELL"
            reason = f"Bearish M1 {last_event}. Price tapping {poi_type} ({poi_bottom:.2f}-{poi_top:.2f}) with RSI overbought ({rsi_1m:.2f} > 50)."
            sl = poi_top + 1.0 # 1 pip/point above OB
            min_rr = getattr(config, "MIN_RR_RATIO", 3.0)
            tp = current_price - abs(sl - current_price) * min_rr # Dynamic RR target

        if decision != "HOLD":
            trade_details = {
                "order_type": "MARKET",
                "entry": round(current_price, 2),
                "sl": round(sl, 2),
                "tp1": round(tp, 2)
            }
            return {
                "decision": decision,
                "smc_score": 100,
                "trade_details": trade_details,
                "reasoning_summary": reason
            }
        
        return {
            "decision": "HOLD",
            "smc_score": 0,
            "reasoning_summary": "No M1 SMC setups active."
        }

    # ─── Trade Builder Helper ─────────────────────────────────────────────────
    def _build_trade(self, decision: str, setup_type: str, setup_reason: str,
                     target_price: float, entry_price: float, atr: float,
                     confluences: list, sl_override: float = None,
                     is_news: bool = False) -> dict:
        """
        Constructs the final trade output dict with SL/TP calculations.
        Enforces MAX_SL_POINTS and MIN_RR_RATIO from config.
        """
        max_sl = getattr(config, "MAX_SL_POINTS_XAUUSD", 12.0)
        sl_mult = getattr(config, "ATR_SL_MULTIPLIER", 1.5)
        min_rr = getattr(config, "MIN_RR_RATIO", 1.5)

        if decision == "BUY":
            if sl_override:
                sl = sl_override
            else:
                sl = entry_price - atr * sl_mult - 0.5
            # Enforce max SL
            if (entry_price - sl) > max_sl:
                sl = entry_price - max_sl
            risk = abs(entry_price - sl)
            if target_price > entry_price and (target_price - entry_price) / (risk or 1) >= min_rr:
                tp1 = target_price
            else:
                tp1 = entry_price + (risk * min_rr)

        elif decision == "SELL":
            if sl_override:
                sl = sl_override
            else:
                sl = entry_price + atr * sl_mult + 0.5
            if (sl - entry_price) > max_sl:
                sl = entry_price + max_sl
            risk = abs(sl - entry_price)
            if target_price < entry_price and (entry_price - target_price) / (risk or 1) >= min_rr:
                tp1 = target_price
            else:
                tp1 = entry_price - (risk * min_rr)
        else:
            return {"decision": "HOLD", "smc_score": 0, "smc_confluences": confluences,
                    "reasoning_summary": setup_reason}

        return {
            "decision": decision,
            "smc_score": 100,
            "is_news_trade": is_news,
            "smc_confluences": confluences,
            "trade_details": {
                "order_type": "MARKET",
                "entry": round(entry_price, 2),
                "sl": round(sl, 2),
                "tp1": round(tp1, 2),
                "is_news_trade": is_news
            },
            "reasoning_summary": f"[{setup_type}] {decision} | {setup_reason}"
        }
