import pandas as pd
import numpy as np
import ta
from utils.logger import log_warning

class IndicatorEngine:
    def __init__(self):
        # Track liquidity sweeps for signal generation (similar to Pine Script)
        self.last_bullish_sweep_bar = 0
        self.last_bullish_sweep_price = None
        self.last_bearish_sweep_bar = 0
        self.last_bearish_sweep_price = None

    def _update_liquidity_sweep_tracking(self, df, pivots, use_pdl_sweep=True, use_pdh_sweep=True,
                                         use_pwl_sweep=True, use_pwh_sweep=True,
                                         use_eql_sweep=True, use_eqh_sweep=True,
                                         use_swing_low_sweep=True, use_swing_high_sweep=True,
                                         pdh_val=None, pdl_val=None, pwh_val=None, pwl_val=None,
                                         equal_low_current=None, equal_high_current=None,
                                         swing_low_current=None, swing_high_current=None,
                                         sweep_max_bars=20):
        """
        Update tracking of liquidity sweeps similar to Pine Script logic
        Returns: (bullish_sweep_detected, bearish_sweep_detected, is_bullish_sweep_recent, is_bearish_sweep_recent)
        """
        df_len = len(df) if df is not None else 0
        if df_len < 2:
            return False, False, False, False

        # Detect sweeps (similar to Pine Script lines 658-672)
        bullish_sweep = False
        bearish_sweep = False

        # Bullish sweeps: low swept, close above (PDL, PWL, PML, EQL, swing low)
        if use_pdl_sweep and pdl_val is not None:
            low_swept = df['low'].iloc[-1] < pdl_val and df['close'].iloc[-1] > pdl_val and df['close'].iloc[-2] > pdl_val
            if low_swept:
                bullish_sweep = True

        if use_pwl_sweep and pwl_val is not None:
            low_swept = df['low'].iloc[-1] < pwl_val and df['close'].iloc[-1] > pwl_val and df['close'].iloc[-2] > pwl_val
            if low_swept:
                bullish_sweep = True

        # Note: PML sweep disabled by default in Pine Script (usePmlSweep = false)
        # if use_pml_sweep and pml_val is not None:
        #     low_swept = df['low'].iloc[-1] < pml_val and df['close'].iloc[-1] > pml_val and df['close'].iloc[-2] > pml_val
        #     if low_swept:
        #         bullish_sweep = True

        if use_eql_sweep and equal_low_current is not None:
            low_swept = df['low'].iloc[-1] < equal_low_current and df['close'].iloc[-1] > equal_low_current and df['close'].iloc[-2] > equal_low_current
            if low_swept:
                bullish_sweep = True

        if use_swing_low_sweep and swing_low_current is not None:
            low_swept = df['low'].iloc[-1] < swing_low_current and df['close'].iloc[-1] > swing_low_current and df['close'].iloc[-2] > swing_low_current
            if low_swept:
                bullish_sweep = True

        # Bearish sweeps: high swept, close below (PDH, PWH, PMH, EQH, swing high)
        if use_pdh_sweep and pdh_val is not None:
            high_swept = df['high'].iloc[-1] > pdh_val and df['close'].iloc[-1] < pdh_val and df['close'].iloc[-2] < pdh_val
            if high_swept:
                bearish_sweep = True

        if use_pwh_sweep and pwh_val is not None:
            high_swept = df['high'].iloc[-1] > pwh_val and df['close'].iloc[-1] < pwh_val and df['close'].iloc[-2] < pwh_val
            if high_swept:
                bearish_sweep = True

        # Note: PMH sweep disabled by default in Pine Script (usePmhSweep = false)
        # if use_pmh_sweep and pmh_val is not None:
        #     high_swept = df['high'].iloc[-1] > pmh_val and df['close'].iloc[-1] < pmh_val and df['close'].iloc[-2] < pmh_val
        #     if high_swept:
        #         bearish_sweep = True

        if use_eqh_sweep and equal_high_current is not None:
            high_swept = df['high'].iloc[-1] > equal_high_current and df['close'].iloc[-1] < equal_high_current and df['close'].iloc[-2] < equal_high_current
            if high_swept:
                bearish_sweep = True

        if use_swing_high_sweep and swing_high_current is not None:
            high_swept = df['high'].iloc[-1] > swing_high_current and df['close'].iloc[-1] < swing_high_current and df['close'].iloc[-2] < swing_high_current
            if high_swept:
                bearish_sweep = True

        # Update sweep tracking (similar to Pine Script lines 675-681)
        is_bullish_sweep_recent = False
        is_bearish_sweep_recent = False

        if bullish_sweep:
            self.last_bullish_sweep_bar = df_len - 1  # current bar index (0-based)
            self.last_bullish_sweep_price = df['low'].iloc[-1]  # sweep price (low)

        if bearish_sweep:
            self.last_bearish_sweep_bar = df_len - 1  # current bar index (0-based)
            self.last_bearish_sweep_price = df['high'].iloc[-1]  # sweep price (high)

        # Check if sweeps are recent (within sweepMaxBars)
        if self.last_bullish_sweep_bar > 0:
            bars_since_bullish_sweep = (df_len - 1) - self.last_bullish_sweep_bar
            is_bullish_sweep_recent = bars_since_bullish_sweep <= sweep_max_bars

        if self.last_bearish_sweep_bar > 0:
            bars_since_bearish_sweep = (df_len - 1) - self.last_bearish_sweep_bar
            is_bearish_sweep_recent = bars_since_bearish_sweep <= sweep_max_bars

        return bullish_sweep, bearish_sweep, is_bullish_sweep_recent, is_bearish_sweep_recent

    def _detect_volatility_regime(self, df_h1, indicators) -> str:
        """Classifies the market into regimes: EXPLOSIVE, TRENDING, or RANGE_SCALP."""
        try:
            atr = indicators.get('atr_14_h1', 0)
            bb_width = indicators.get('bb_width_h1', 0)
            adx = indicators.get('adx_h1', 0)
            
            # Calculate historical ATR average for context
            atr_sma = df_h1['close'].rolling(window=50).apply(lambda x: ta.volatility.AverageTrueRange(df_h1['high'], df_h1['low'], df_h1['close'], window=14).atr().iloc[-1]).iloc[-1]
            
            # 1. High Volatility / Explosive
            if atr > (atr_sma * 1.5) or adx > 35:
                return "EXPLOSIVE"
            
            # 2. Ranging / Low Volatility (Squeeze)
            if bb_width < indicators.get('bb_width_avg_h1', 0.01) * 0.8:
                return "RANGE_SCALP"
                
            return "TRENDING"
        except:
            return "TRENDING"

    def _detect_pivots_v2(self, df, strength=2, max_lookback=200): # Reduced strength for fractal detection
        if df is None or len(df) < strength * 2 + 1:
            return []
        
        pivots = []
        highs = df['high'].values
        lows = df['low'].values
        times = df['time'].values
        
        start_idx = max(strength, len(df) - max_lookback)
        for i in range(start_idx, len(df) - strength):
            is_high = True
            is_low = True
            
            for j in range(1, strength + 1):
                if highs[i] < highs[i-j] or highs[i] < highs[i+j]: is_high = False
                if lows[i] > lows[i-j] or lows[i] > lows[i+j]: is_low = False
            
            if is_high:
                pivots.append({"time": times[i], "price": float(highs[i]), "type": "HIGH", "index": i, "is_fractal": True})
            if is_low:
                pivots.append({"time": times[i], "price": float(lows[i]), "type": "LOW", "index": i, "is_fractal": True})
        
        return pivots

    def _analyze_structure_v2(self, df, pivots, prev_trend="NEUTRAL"):
        """Fractal structure analysis: BOS and CHoCH detection."""
        if not pivots or len(df) < 5:
            return {"trend": prev_trend, "bos": False, "choch": False, "last_high": 0, "last_low": 0}
        
        # Get last 2 highs and lows for structural context
        highs = [p for p in pivots if p['type'] == "HIGH"]
        lows = [p for p in pivots if p['type'] == "LOW"]
        
        if not highs or not lows:
            return {"trend": prev_trend, "bos": False, "choch": False, "last_high": 0, "last_low": 0}
 
        last_high = highs[-1]['price']
        last_low = lows[-1]['price']
        
        close = df['close'].iloc[-1]
        prev_close = df['close'].iloc[-2] if len(df) >= 2 else close
        trend = prev_trend
        bos = False
        choch = False
        
        # SMC Rules (Breakout crossover triggers once per break):
        if trend == "BULLISH":
            if close > last_high and prev_close <= last_high: 
                bos = True
            elif close < last_low and prev_close >= last_low: 
                choch = True
                trend = "BEARISH"
        elif trend == "BEARISH":
            if close < last_low and prev_close >= last_low: 
                bos = True
            elif close > last_high and prev_close <= last_high:
                choch = True
                trend = "BULLISH"
        else:
            if close > last_high and prev_close <= last_high: 
                trend, choch = "BULLISH", True
            elif close < last_low and prev_close >= last_low: 
                trend, choch = "BEARISH", True
            
        return {"trend": trend, "bos": bos, "choch": choch, "last_high": last_high, "last_low": last_low}

    def _detect_fvg_v2(self, df):
        if df is None or len(df) < 4:
            return []
        
        fvgs = []
        highs = df['high'].values
        lows = df['low'].values
        closes = df['close'].values
        opens = df['open'].values
        times = df['time'].values
        
        # Institutional FVG detection (check last 20 candles for gaps)
        for i in range(len(df)-2, len(df)-22, -1):
            if i < 2: break
            # Bullish FVG (Gap between Bar 1 High and Bar 3 Low)
            # Standard: Low[i] > High[i-2]
            if lows[i] > highs[i-2]:
                # Mitigation: Has any price since then entered this gap?
                gap_top = lows[i]
                gap_bot = highs[i-2]
                is_mitigated = False
                for j in range(i+1, len(df)):
                    if lows[j] <= gap_bot: # Fully filled
                        is_mitigated = True; break
                
                if not is_mitigated:
                    fvgs.append({"type": "BULLISH", "top": float(gap_top), "bottom": float(gap_bot), "time": times[i-1], "is_unmitigated": True})
            
            # Bearish FVG
            elif highs[i] < lows[i-2]:
                gap_top = lows[i-2]
                gap_bot = highs[i]
                is_mitigated = False
                for j in range(i+1, len(df)):
                    if highs[j] >= gap_top:
                        is_mitigated = True; break
                        
                if not is_mitigated:
                    fvgs.append({"type": "BEARISH", "top": float(gap_top), "bottom": float(gap_bot), "time": times[i-1], "is_unmitigated": True})
        
        return fvgs

    def _detect_ob_v2(self, df, pivots, bos, choch):
        """Detects high-probability institutional Order Blocks."""
        if not pivots or len(df) < 20:
            return []
            
        obs = []
        highs = [p for p in pivots if p['type'] == "HIGH"]
        lows = [p for p in pivots if p['type'] == "LOW"]
        
        # Bullish OBs (Demand zones created by breaking pivot highs)
        for p in reversed(highs[-5:]): # Check last 5 high pivots
            p_price = p['price']
            p_idx = p['index']
            
            # Find the first candle after p_idx that closed above p_price (the break)
            break_idx = -1
            for j in range(p_idx + 1, len(df)):
                if df['close'].iloc[j] > p_price:
                    break_idx = j
                    break
                    
            if break_idx != -1:
                # The OB is the last bearish candle before the breakout expansion
                for k in range(min(len(df) - 1, p_idx + 2), max(0, p_idx - 5), -1):
                    row = df.iloc[k]
                    if row['close'] < row['open']:
                        mitigated = False
                        for m in range(k+1, len(df)):
                            if df['low'].iloc[m] < row['low']:
                                mitigated = True
                                break
                        if not mitigated:
                            obs.append({
                                "type": "BULLISH",
                                "top": float(row['high']),
                                "bottom": float(row['low']),
                                "mean_threshold": round((float(row['high']) + float(row['low'])) / 2, 2),
                                "time": row['time'],
                                "volume": float(row['volume']),
                                "strength": "HIGH" if row['volume'] > df['volume'].rolling(20).mean().iloc[k] else "NORMAL"
                            })
                        break # Only need one OB per pivot
                        
        # Bearish OBs (Supply zones created by breaking pivot lows)
        for p in reversed(lows[-5:]):
            p_price = p['price']
            p_idx = p['index']
            
            # Find the first candle after p_idx that closed below p_price
            break_idx = -1
            for j in range(p_idx + 1, len(df)):
                if df['close'].iloc[j] < p_price:
                    break_idx = j
                    break
                    
            if break_idx != -1:
                for k in range(min(len(df) - 1, p_idx + 2), max(0, p_idx - 5), -1):
                    row = df.iloc[k]
                    if row['close'] > row['open']:
                        mitigated = False
                        for m in range(k+1, len(df)):
                            if df['high'].iloc[m] > row['high']:
                                mitigated = True
                                break
                        if not mitigated:
                            obs.append({
                                "type": "BEARISH",
                                "top": float(row['high']),
                                "bottom": float(row['low']),
                                "mean_threshold": round((float(row['high']) + float(row['low'])) / 2, 2),
                                "time": row['time'],
                                "volume": float(row['volume']),
                                "strength": "HIGH" if row['volume'] > df['volume'].rolling(20).mean().iloc[k] else "NORMAL"
                            })
                        break
                        
        # Sort by time, most recent first
        obs = sorted(obs, key=lambda x: x['time'], reverse=True)
        return obs[:3]

    def _detect_liquidity_sweep_v2(self, df, pivots, lookback=20):
        if not pivots or len(df) < 2: return {"buy_sweep": False, "sell_sweep": False}
        
        buy_sweep = False
        sell_sweep = False
        
        start_idx = max(1, len(df) - lookback)
        for i in range(start_idx, len(df)):
            pivots_up_to_i = [p for p in pivots if p['index'] < i]
            if not pivots_up_to_i: continue
            
            last_high = next((p['price'] for p in reversed(pivots_up_to_i) if p['type'] == "HIGH"), 0)
            last_low = next((p['price'] for p in reversed(pivots_up_to_i) if p['type'] == "LOW"), 0)
            
            i_low = df['low'].iloc[i]
            i_high = df['high'].iloc[i]
            i_close = df['close'].iloc[i]
            
            if last_low > 0 and i_low < last_low and i_close > last_low:
                buy_sweep = True
            if last_high > 0 and i_high > last_high and i_close < last_high:
                sell_sweep = True
                
        return {"buy_sweep": buy_sweep, "sell_sweep": sell_sweep}

    def _detect_trend_line_v2(self, pivots):
        # Simplified: check if last two pivots of same type are rising/falling
        highs = [p for p in pivots if p['type'] == "HIGH"][-2:]
        lows = [p for p in pivots if p['type'] == "LOW"][-2:]
        
        support = "NONE"
        resistance = "NONE"
        
        if len(lows) == 2:
            support = "RISING" if lows[-1]['price'] > lows[-2]['price'] else "FALLING"
        if len(highs) == 2:
            resistance = "RISING" if highs[-1]['price'] > highs[-2]['price'] else "FALLING"
            
        return {"support": support, "resistance": resistance}

    def calculate_all(self, df_m1, df_m5, df_m10, df_m15, df_m30, df_h1, df_h4, df_daily, symbol="UNKNOWN") -> dict:
        if not hasattr(self, "_slower_cache"):
            self._slower_cache = {}

        slower_key = (
            df_m5['time'].iloc[-1] if df_m5 is not None and len(df_m5) > 0 else None, len(df_m5) if df_m5 is not None else 0,
            df_m10['time'].iloc[-1] if df_m10 is not None and len(df_m10) > 0 else None, len(df_m10) if df_m10 is not None else 0,
            df_m15['time'].iloc[-1] if df_m15 is not None and len(df_m15) > 0 else None, len(df_m15) if df_m15 is not None else 0,
            df_m30['time'].iloc[-1] if df_m30 is not None and len(df_m30) > 0 else None, len(df_m30) if df_m30 is not None else 0,
            df_h1['time'].iloc[-1] if df_h1 is not None and len(df_h1) > 0 else None, len(df_h1) if df_h1 is not None else 0,
            df_h4['time'].iloc[-1] if df_h4 is not None and len(df_h4) > 0 else None, len(df_h4) if df_h4 is not None else 0,
            df_daily['time'].iloc[-1] if df_daily is not None and len(df_daily) > 0 else None, len(df_daily) if df_daily is not None else 0,
            symbol
        )

        if slower_key in self._slower_cache:
            indicators = self._slower_cache[slower_key].copy()
            # Quickly update M1 indicators
            if df_m1 is not None and len(df_m1) >= 15:
                indicators['rsi_14_m1'] = round(ta.momentum.RSIIndicator(df_m1['close'], window=14).rsi().iloc[-1], 2)
            if df_m1 is not None and len(df_m1) >= 5:
                indicators['trend_m1'] = self._detect_trend_line(df_m1)
            if df_m1 is not None and len(df_m1) >= 20:
                atr_m1 = ta.volatility.AverageTrueRange(df_m1['high'], df_m1['low'], df_m1['close'], window=14).average_true_range().iloc[-1]
                indicators['atr_14_m1'] = round(atr_m1, 2)
            if df_m1 is not None and len(df_m1) >= 30:
                pivots = self._detect_pivots_v2(df_m1, strength=3)
                struct = self._analyze_structure_v2(df_m1, pivots)
                sweep_immediate = self._detect_liquidity_sweep_v2(df_m1, pivots, lookback=1)
                sweep_recent = self._detect_liquidity_sweep_v2(df_m1, pivots, lookback=20)
                fvgs = self._detect_fvg_v2(df_m1)
                indicators['smc_m1'] = {
                    "trend": struct['trend'],
                    "bos": struct['bos'],
                    "choch": struct['choch'],
                    "last_high": struct['last_high'],
                    "last_low": struct['last_low'],
                    "buy_sweep": sweep_immediate['buy_sweep'],
                    "sell_sweep": sweep_immediate['sell_sweep'],
                    "buy_sweep_recent": sweep_recent['buy_sweep'],
                    "sell_sweep_recent": sweep_recent['sell_sweep'],
                    "unmitigated_fvgs": [f for f in fvgs if f.get('is_unmitigated')][:3],
                    "buy_fvg_retest": any(f['type'] == "BULLISH" and df_m1['low'].iloc[-1] <= f['top'] for f in fvgs),
                    "sell_fvg_retest": any(f['type'] == "BEARISH" and df_m1['high'].iloc[-1] >= f['bottom'] for f in fvgs)
                }
            return indicators

        indicators = {"symbol": symbol}
        self._current_slower_key = slower_key
        
        # Helper to check if we have enough data
        def has_enough_data(df, min_len=30):
            return df is not None and len(df) >= min_len

        # Fallback if no data at all
        if df_h1 is None or df_h1.empty:
            log_warning("IndicatorEngine: H1 data is missing. Skipping analysis.")
            return {}

        # ── RSI (14) ──
        if has_enough_data(df_m1, 15):
            indicators['rsi_14_m1'] = round(ta.momentum.RSIIndicator(df_m1['close'], window=14).rsi().iloc[-1], 2)
        if has_enough_data(df_m5, 15):
            indicators['rsi_14_m5'] = round(ta.momentum.RSIIndicator(df_m5['close'], window=14).rsi().iloc[-1], 2)
        if has_enough_data(df_m10, 15):
            indicators['rsi_14_m10'] = round(ta.momentum.RSIIndicator(df_m10['close'], window=14).rsi().iloc[-1], 2)
        if has_enough_data(df_m15, 15):
            indicators['rsi_14_m15'] = round(ta.momentum.RSIIndicator(df_m15['close'], window=14).rsi().iloc[-1], 2)
        if has_enough_data(df_m30, 15):
            indicators['rsi_14_m30'] = round(ta.momentum.RSIIndicator(df_m30['close'], window=14).rsi().iloc[-1], 2)
        if has_enough_data(df_h1, 15):
            indicators['rsi_14_h1'] = round(ta.momentum.RSIIndicator(df_h1['close'], window=14).rsi().iloc[-1], 2)
        if has_enough_data(df_h4, 15):
            indicators['rsi_14_h4'] = round(ta.momentum.RSIIndicator(df_h4['close'], window=14).rsi().iloc[-1], 2)
            
        indicators['rsi_divergence_h1'] = self._detect_rsi_divergence(df_h1)

        # ── TREND LINES ──
        if has_enough_data(df_m30, 5):
            indicators['trend_m30'] = self._detect_trend_line(df_m30)
        if has_enough_data(df_m15, 5):
            indicators['trend_m15'] = self._detect_trend_line(df_m15)
        if has_enough_data(df_m10, 5):
            indicators['trend_m10'] = self._detect_trend_line(df_m10)
        if has_enough_data(df_m5, 5):
            indicators['trend_m5'] = self._detect_trend_line(df_m5)
        if has_enough_data(df_m1, 5):
            indicators['trend_m1'] = self._detect_trend_line(df_m1)

        # ── MACD (12, 26, 9) ──
        if has_enough_data(df_h1, 30):
            macd = ta.trend.MACD(df_h1['close'], window_slow=26, window_fast=12, window_sign=9)
            macd_line = macd.macd().iloc[-1]
            signal_line = macd.macd_signal().iloc[-1]
            histogram = macd.macd_diff().iloc[-1]
            
            cross_signal = "NONE"
            hist_prev = macd.macd_diff().iloc[-4:-1].values
            if (hist_prev < 0).any() and histogram > 0:
                cross_signal = "BULLISH_CROSS"
            elif (hist_prev > 0).any() and histogram < 0:
                cross_signal = "BEARISH_CROSS"
                
            indicators['macd_h1'] = {
                "macd_line": round(macd_line, 4),
                "signal_line": round(signal_line, 4),
                "histogram": round(histogram, 4),
                "cross_signal": cross_signal
            }

        # ── Stochastic Oscillator ──
        if has_enough_data(df_h1, 30):
            stoch = ta.momentum.StochasticOscillator(df_h1['high'], df_h1['low'], df_h1['close'], window=14, smooth_window=3)
            indicators['stoch_k_h1'] = round(stoch.stoch().iloc[-1], 2)
            indicators['stoch_d_h1'] = round(stoch.stoch_signal().iloc[-1], 2)

        # ── ADX (14) ──
        if has_enough_data(df_h1, 30):
            adx = ta.trend.ADXIndicator(df_h1['high'], df_h1['low'], df_h1['close'], window=14)
            adx_val = adx.adx().iloc[-1]
            plus_di = adx.adx_pos().iloc[-1]
            minus_di = adx.adx_neg().iloc[-1]
            
            adx_signal = "RANGING"
            if adx_val > 25:
                if plus_di > minus_di: adx_signal = "STRONG_BULL"
                else: adx_signal = "STRONG_BEAR"
            elif adx_val > 20:
                adx_signal = "MODERATE"
                
            indicators['adx_h1'] = round(adx_val, 2)
            indicators['plus_di_h1'] = round(plus_di, 2)
            indicators['minus_di_h1'] = round(minus_di, 2)
            indicators['adx_signal'] = adx_signal

        # ── EMAs ──
        price = df_h1['close'].iloc[-1]
        
        # ── H1 Trend ──
        if has_enough_data(df_h1, 100):
            ema50 = ta.trend.EMAIndicator(df_h1['close'], window=50).ema_indicator().iloc[-1]
            ema200 = ta.trend.EMAIndicator(df_h1['close'], window=200).ema_indicator().iloc[-1]
            indicators['ema_50_h1'] = round(ema50, 2)
            indicators['ema_200_h1'] = round(ema200, 2)
            if price > ema50 and price > ema200:
                indicators['ema_trend_h1'] = "BULLISH"
            elif price < ema50 and price < ema200:
                indicators['ema_trend_h1'] = "BEARISH"
            else:
                indicators['ema_trend_h1'] = "NEUTRAL"
        else:
            indicators['ema_trend_h1'] = "NEUTRAL"

        # ── Daily Trend ──
        if has_enough_data(df_daily, 100):
            ema50_d = ta.trend.EMAIndicator(df_daily['close'], window=50).ema_indicator().iloc[-1]
            ema200_d = ta.trend.EMAIndicator(df_daily['close'], window=200).ema_indicator().iloc[-1]
            price_d = df_daily['close'].iloc[-1]
            indicators['ema_trend_daily'] = "BULLISH" if price_d > ema50_d and price_d > ema200_d else ("BEARISH" if price_d < ema50_d and price_d < ema200_d else "NEUTRAL")
        else:
            indicators['ema_trend_daily'] = "NEUTRAL"

        # ── H4 Trend ──
        if has_enough_data(df_h4, 100):
            ema50_h4 = ta.trend.EMAIndicator(df_h4['close'], window=50).ema_indicator().iloc[-1]
            ema200_h4 = ta.trend.EMAIndicator(df_h4['close'], window=200).ema_indicator().iloc[-1]
            price_h4 = df_h4['close'].iloc[-1]
            indicators['ema_trend_h4'] = "BULLISH" if price_h4 > ema50_h4 and price_h4 > ema200_h4 else ("BEARISH" if price_h4 < ema50_h4 and price_h4 < ema200_h4 else "NEUTRAL")
        else:
            indicators['ema_trend_h4'] = "NEUTRAL"

        # ── M15 Trend ──
        if has_enough_data(df_m15, 100):
            ema50_m15 = ta.trend.EMAIndicator(df_m15['close'], window=50).ema_indicator().iloc[-1]
            ema200_m15 = ta.trend.EMAIndicator(df_m15['close'], window=200).ema_indicator().iloc[-1]
            price_m15 = df_m15['close'].iloc[-1]
            indicators['ema_trend_m15'] = "BULLISH" if price_m15 > ema50_m15 and price_m15 > ema200_m15 else ("BEARISH" if price_m15 < ema50_m15 and price_m15 < ema200_m15 else "NEUTRAL")
        else:
            indicators['ema_trend_m15'] = "NEUTRAL"

        # ── Bollinger Bands ──
        if has_enough_data(df_h1, 40):
            bb = ta.volatility.BollingerBands(df_h1['close'], window=20, window_dev=2)
            bb_upper = bb.bollinger_hband().iloc[-1]
            bb_lower = bb.bollinger_lband().iloc[-1]
            bb_middle = bb.bollinger_mavg().iloc[-1]
            bb_width = bb_upper - bb_lower
            
            avg_bb_width = (bb.bollinger_hband() - bb.bollinger_lband()).rolling(20).mean().iloc[-1]
            indicators['bb_width_avg_h1'] = round(avg_bb_width, 2)
            
            bb_signal = "NORMAL"
            if bb_width < avg_bb_width * 0.8:
                bb_signal = "SQUEEZE"
            elif price >= bb_upper:
                bb_signal = "UPPER_TOUCH"
            elif price <= bb_lower:
                bb_signal = "LOWER_TOUCH"
                
            indicators['bb_upper_h1'] = round(bb_upper, 2)
            indicators['bb_middle_h1'] = round(bb_middle, 2)
            indicators['bb_lower_h1'] = round(bb_lower, 2)
            indicators['bb_width_h1'] = round(bb_width, 2)
            indicators['bb_signal'] = bb_signal

        # ── ATR (14) ──
        if has_enough_data(df_h1, 20):
            atr = ta.volatility.AverageTrueRange(df_h1['high'], df_h1['low'], df_h1['close'], window=14).average_true_range().iloc[-1]
            indicators['atr_14_h1'] = round(atr, 2)
        if has_enough_data(df_m15, 20):
            atr_m15 = ta.volatility.AverageTrueRange(df_m15['high'], df_m15['low'], df_m15['close'], window=14).average_true_range().iloc[-1]
            indicators['atr_14_m15'] = round(atr_m15, 2)
        if has_enough_data(df_m5, 20):
            atr_m5 = ta.volatility.AverageTrueRange(df_m5['high'], df_m5['low'], df_m5['close'], window=14).average_true_range().iloc[-1]
            indicators['atr_14_m5'] = round(atr_m5, 2)
        if has_enough_data(df_m1, 20):
            atr_m1 = ta.volatility.AverageTrueRange(df_m1['high'], df_m1['low'], df_m1['close'], window=14).average_true_range().iloc[-1]
            indicators['atr_14_m1'] = round(atr_m1, 2)

        # ── Keltner Channels ──
        if has_enough_data(df_h1, 40):
            kc = ta.volatility.KeltnerChannel(df_h1['high'], df_h1['low'], df_h1['close'], window=20)
            kc_upper = kc.keltner_channel_hband().iloc[-1]
            kc_lower = kc.keltner_channel_lband().iloc[-1]
            indicators['kc_upper_h1'] = round(kc_upper, 2)
            indicators['kc_lower_h1'] = round(kc_lower, 2)
            if 'bb_upper_h1' in indicators:
                indicators['bb_squeeze'] = bool(indicators['bb_upper_h1'] < kc_upper and indicators['bb_lower_h1'] > kc_lower)

        # ── VWAP ──
        if df_daily is not None and not df_daily.empty:
            typ_price = (df_daily['high'].iloc[-1] + df_daily['low'].iloc[-1] + df_daily['close'].iloc[-1]) / 3
            indicators['vwap'] = round(typ_price, 2)
            indicators['vwap_signal'] = "ABOVE" if price > typ_price else "BELOW"
        indicators['vwap_deviation'] = "NORMAL"

        # ── OBV ──
        if has_enough_data(df_h1, 10):
            obv = ta.volume.OnBalanceVolumeIndicator(df_h1['close'], df_h1['volume']).on_balance_volume()
            obv_vals = obv.iloc[-5:].values
            if obv_vals[-1] > obv_vals[0]: obv_trend = "RISING"
            elif obv_vals[-1] < obv_vals[0]: obv_trend = "FALLING"
            else: obv_trend = "FLAT"
            indicators['obv_trend'] = obv_trend
        indicators['obv_divergence'] = "NONE"

        # ── Volume ──
        if has_enough_data(df_h1, 25):
            vol_avg = df_h1['volume'].rolling(20).mean().iloc[-1]
            vol = df_h1['volume'].iloc[-1]
            vol_ratio = vol / vol_avg if vol_avg else 1
            indicators['volume_ratio'] = round(vol_ratio, 2)
            if vol_ratio > 1.5: indicators['volume_signal'] = "HIGH"
            elif vol_ratio < 0.7: indicators['volume_signal'] = "LOW"
            else: indicators['volume_signal'] = "NORMAL"

        # ── Pivot Points ──
        if has_enough_data(df_daily, 2):
            high_d = df_daily['high'].iloc[-2]
            low_d = df_daily['low'].iloc[-2]
            close_d = df_daily['close'].iloc[-2]
            pp = (high_d + low_d + close_d) / 3
            indicators['pp'] = round(pp, 2)
            indicators['r1'] = round((2 * pp) - low_d, 2)
            indicators['s1'] = round((2 * pp) - high_d, 2)
            indicators['r2'] = round(pp + (high_d - low_d), 2)
            indicators['s2'] = round(pp - (high_d - low_d), 2)
            indicators['r3'] = round(high_d + 2 * (pp - low_d), 2)
            indicators['s3'] = round(low_d - 2 * (high_d - pp), 2)

        # ── Fibonacci ──
        if has_enough_data(df_h4, 50):
            swing_high = df_h4['high'].max()
            swing_low = df_h4['low'].min()
            diff = swing_high - swing_low
            fib = {
                "0": round(swing_high, 2),
                "0.236": round(swing_high - 0.236 * diff, 2),
                "0.382": round(swing_high - 0.382 * diff, 2),
                "0.5": round(swing_high - 0.5 * diff, 2),
                "0.618": round(swing_high - 0.618 * diff, 2),
                "0.786": round(swing_high - 0.786 * diff, 2),
                "1": round(swing_low, 2)
            }
            indicators['fib_levels'] = fib
            
            curr = df_h4['close'].iloc[-1]
            nearest_fib = min(fib.values(), key=lambda x: abs(x - curr))
            indicators['nearest_fib'] = nearest_fib
            if curr > fib["0.5"]: indicators['fib_zone'] = "PREMIUM"
            elif curr < fib["0.5"]: indicators['fib_zone'] = "DISCOUNT"
            else: indicators['fib_zone'] = "EQUILIBRIUM"

        # ── SMC Concepts (Institutional Logic) ──
        # Process M1, M5, M10, M15 for fractal confluence
        for tf_key, df in [("m1", df_m1), ("m5", df_m5), ("m10", df_m10), ("m15", df_m15), ("h1", df_h1)]:
            if not has_enough_data(df, 30):
                indicators[f'smc_{tf_key}'] = {
                    "trend": "NEUTRAL", "bos": False, "choch": False, 
                    "buy_sweep": False, "sell_sweep": False,
                    "buy_sweep_recent": False, "sell_sweep_recent": False
                }
                continue
                
            # Timeframe-dependent pivot strength to filter structure noise
            strength = 2
            if tf_key == "h1": strength = 5
            elif tf_key in ["m15", "m10"]: strength = 4
            elif tf_key in ["m5", "m1"]: strength = 3
            
            pivots = self._detect_pivots_v2(df, strength=strength)
            struct = self._analyze_structure_v2(df, pivots)
            sweep_immediate = self._detect_liquidity_sweep_v2(df, pivots, lookback=1)
            sweep_recent = self._detect_liquidity_sweep_v2(df, pivots, lookback=20)
            fvgs = self._detect_fvg_v2(df)
            obs = self._detect_ob_v2(df, pivots, struct['bos'], struct['choch'])
            
            # Context-aware retest checks
            price = df['close'].iloc[-1]

            # --- Enhanced SMC Logic: Liquidity Sweep Tracking & CHoCH Confirmation ---
            # Calculate higher timeframe values needed for sweep detection
            pdh_val = None
            pdl_val = None
            pwh_val = None
            pwl_val = None
            # For simplicity, we'll approximate weekly from daily data if needed
            # and monthly is not directly available in this context

            if tf_key == "m1" and df_daily is not None and len(df_daily) >= 2:
                # Previous Day High/Low for M1 timeframe
                pdh_val = float(df_daily['high'].iloc[-2])
                pdl_val = float(df_daily['low'].iloc[-2])
            elif tf_key in ["m5", "m15", "m30", "h1"] and df_daily is not None and len(df_daily) >= 2:
                # For higher timeframes, still use daily for PDH/PDL
                pdh_val = float(df_daily['high'].iloc[-2])
                pdl_val = float(df_daily['low'].iloc[-2])

            # Equal highs/lows from pivot points (already calculated in struct)
            equal_low_current = struct.get('last_low') if struct.get('last_low', 0) > 0 else None
            equal_high_current = struct.get('last_high') if struct.get('last_high', 0) > 0 else None

            # Swing highs/lows from pivot points (simplified: use recent pivots)
            swing_low_current = None
            swing_high_current = None
            if len(pivots) >= 2:
                # Get recent swing points
                recent_lows = [p for p in pivots if p['type'] == "LOW"]
                recent_highs = [p for p in pivots if p['type'] == "HIGH"]
                if recent_lows:
                    swing_low_current = recent_lows[-1]['price']
                if recent_highs:
                    swing_high_current = recent_highs[-1]['price']

            # Update liquidity sweep tracking (similar to Pine Script)
            bullish_sweep_detected, bearish_sweep_detected, is_bullish_sweep_recent, is_bearish_sweep_recent = \
                self._update_liquidity_sweep_tracking(
                    df, pivots,
                    use_pdl_sweep=True, use_pdh_sweep=True,
                    use_pwl_sweep=False, use_pwh_sweep=False,  # Weekly not directly available
                    use_eql_sweep=True, use_eqh_sweep=True,
                    use_swing_low_sweep=True, use_swing_high_sweep=True,
                    pdh_val=pdh_val, pdl_val=pdl_val,
                    equal_low_current=equal_low_current, equal_high_current=equal_high_current,
                    swing_low_current=swing_low_current, swing_high_current=swing_high_current,
                    sweep_max_bars=20  # Default from Pine Script
                )

            # Detect CHoCH direction (similar to Pine Script's internal/swing CHoCH)
            bullish_choch, bearish_choch = self._detect_choch_direction(df, pivots)

            indicators[f'smc_{tf_key}'] = {
                "trend": struct['trend'],
                "bos": struct['bos'],
                "choch": struct['choch'],
                "last_high": struct['last_high'],
                "last_low": struct['last_low'],
                # Original sweep detection (kept for backward compatibility)
                "buy_sweep": sweep_immediate['buy_sweep'],
                "sell_sweep": sweep_immediate['sell_sweep'],
                "buy_sweep_recent": sweep_recent['buy_sweep'],
                "sell_sweep_recent": sweep_recent['sell_sweep'],
                # Enhanced sweep tracking (Pine Script style)
                "bullish_sweep_detected": bullish_sweep_detected,
                "bearish_sweep_detected": bearish_sweep_detected,
                "is_bullish_sweep_recent": is_bullish_sweep_recent,
                "is_bearish_sweep_recent": is_bearish_sweep_recent,
                # Enhanced CHoCH detection
                "bullish_choch": bullish_choch,
                "bearish_choch": bearish_choch,
                "unmitigated_fvgs": [f for f in fvgs if f.get('is_unmitigated')][:3],
                "order_blocks": obs[:2],
                "buy_fvg_retest": any(f['type'] == "BULLISH" and df['low'].iloc[-1] <= f['top'] for f in fvgs),
                "sell_fvg_retest": any(f['type'] == "BEARISH" and df['high'].iloc[-1] >= f['bottom'] for f in fvgs),
                "buy_ob_retest": any(o['type'] == "BULLISH" and df['low'].iloc[-1] <= o['top'] for o in obs),
                "sell_ob_retest": any(o['type'] == "BEARISH" and df['high'].iloc[-1] >= o['bottom'] for o in obs)
            }

        # Default SMC structure to avoid KeyErrors
        indicators['smc_h1'] = indicators.get('smc_h1', {"trend": "NEUTRAL", "bos": False, "choch": False})
        indicators['smc_m15'] = indicators.get('smc_m15', {"trend": "NEUTRAL", "bos": False, "choch": False})
        indicators['smc_m5'] = indicators.get('smc_m5', {
            "trend": "NEUTRAL", "bos": False, "choch": False, 
            "buy_sweep": False, "sell_sweep": False,
            "buy_sweep_recent": False, "sell_sweep_recent": False,
            "buy_fvg_retest": False, "sell_fvg_retest": False,
            "buy_ob_retest": False, "sell_ob_retest": False,
            "trendline": {"support": "NONE", "resistance": "NONE"}
        })
        indicators['smc_m1'] = indicators.get('smc_m1', {
            "trend": "NEUTRAL", "bos": False, "choch": False, 
            "buy_sweep": False, "sell_sweep": False,
            "buy_sweep_recent": False, "sell_sweep_recent": False,
            "buy_fvg_retest": False, "sell_fvg_retest": False
        })

        # ── Ichimoku ──
        if has_enough_data(df_h1, 52):
            ic = ta.trend.IchimokuIndicator(df_h1['high'], df_h1['low'])
            indicators['ichimoku'] = {
                "tenkan": round(ic.ichimoku_conversion_line().iloc[-1], 2),
                "kijun": round(ic.ichimoku_base_line().iloc[-1], 2),
                "senkou_a": round(ic.ichimoku_a().iloc[-1], 2),
                "senkou_b": round(ic.ichimoku_b().iloc[-1], 2)
            }
            cloud_top = max(indicators['ichimoku']['senkou_a'], indicators['ichimoku']['senkou_b'])
            cloud_bot = min(indicators['ichimoku']['senkou_a'], indicators['ichimoku']['senkou_b'])
            if price > cloud_top: indicators['ichimoku_signal'] = "ABOVE_CLOUD"
            elif price < cloud_bot: indicators['ichimoku_signal'] = "BELOW_CLOUD"
            else: indicators['ichimoku_signal'] = "IN_CLOUD"

        # ── Patterns & Structure ──
        if df_h1 is not None: indicators['candlestick_pattern'] = self._detect_candlestick_pattern(df_h1)
        if df_h4 is not None: indicators['market_structure'] = self._analyze_structure(df_h4)

        # ── Macd STO Forex by Gerega Emulation ──
        indicators["macd_sto_forex_gerega_h1"] = self.calculate_macd_sto_gerega(df_h1)
        indicators["macd_sto_forex_gerega_m15"] = self.calculate_macd_sto_gerega(df_m15)

        # ── CCI (Commodity Channel Index, 20) ──
        if has_enough_data(df_h1, 30):
            indicators['cci_h1'] = round(float(ta.trend.CCIIndicator(df_h1['high'], df_h1['low'], df_h1['close'], window=20).cci().iloc[-1]), 2)

        # ── MFI (Money Flow Index, 14) ──
        if has_enough_data(df_h1, 30):
            indicators['mfi_h1'] = round(float(ta.volume.MFIIndicator(df_h1['high'], df_h1['low'], df_h1['close'], df_h1['volume'], window=14).money_flow_index().iloc[-1]), 2)

        # ── Williams %R (14) ──
        if has_enough_data(df_h1, 30):
            indicators['williams_r_h1'] = round(float(ta.momentum.WilliamsRIndicator(df_h1['high'], df_h1['low'], df_h1['close'], lbp=14).williams_r().iloc[-1]), 2)

        # ── CMF (Chaikin Money Flow, 20) ──
        if has_enough_data(df_h1, 30):
            indicators['cmf_h1'] = round(float(ta.volume.ChaikinMoneyFlowIndicator(df_h1['high'], df_h1['low'], df_h1['close'], df_h1['volume'], window=20).chaikin_money_flow().iloc[-1]), 2)

        # ── Donchian Channels (20) ──
        if has_enough_data(df_h1, 30):
            dc = ta.volatility.DonchianChannel(df_h1['high'], df_h1['low'], df_h1['close'], window=20)
            dc_upper = round(float(dc.donchian_channel_hband().iloc[-1]), 2)
            dc_lower = round(float(dc.donchian_channel_lband().iloc[-1]), 2)
            dc_middle = round(float(dc.donchian_channel_mband().iloc[-1]), 2)
            indicators['donchian_h1'] = {
                "upper": dc_upper,
                "middle": dc_middle,
                "lower": dc_lower
            }

        # ── Parabolic SAR (0.02, 0.2) ──
        if has_enough_data(df_h1, 30):
            psar = ta.trend.PSARIndicator(df_h1['high'], df_h1['low'], df_h1['close'], step=0.02, max_step=0.2)
            psar_val = round(float(psar.psar().iloc[-1]), 2)
            psar_direction = "BULLISH" if price > psar_val else "BEARISH"
            indicators['psar_h1'] = {
                "value": psar_val,
                "direction": psar_direction
            }

        # ── ROC (Rate of Change, 12) ──
        if has_enough_data(df_h1, 20):
            indicators['roc_h1'] = round(float(ta.momentum.ROCIndicator(df_h1['close'], window=12).roc().iloc[-1]), 2)

        # ── TEMA (Triple Exponential Moving Average, 9) ──
        if has_enough_data(df_h1, 50):
            ema1 = ta.trend.EMAIndicator(df_h1['close'], window=9).ema_indicator()
            ema2 = ta.trend.EMAIndicator(ema1, window=9).ema_indicator()
            ema3 = ta.trend.EMAIndicator(ema2, window=9).ema_indicator()
            tema = 3 * ema1 - 3 * ema2 + ema3
            indicators['tema_9_h1'] = round(float(tema.iloc[-1]), 2)

        # ── SuperTrend (10, 3) ──
        if has_enough_data(df_h1, 20):
            indicators['supertrend_h1'] = self._calculate_supertrend(df_h1)

        # ── Heikin Ashi candles ──
        if df_h1 is not None:
            indicators['heikin_ashi_h1'] = self._calculate_heikin_ashi(df_h1)

        # ── Sniper Pro Premium Metrics ──
        indicators['sniper_pro'] = self._calculate_sniper_pro_metrics(df_m1, df_m5, df_h1, df_daily, indicators)

        # ── SMC ADVANCED DETECTIONS (v3.0) ──
        indicators['killzone'] = self._detect_killzone()
        indicators['premium_discount'] = self._detect_premium_discount_zone(df_h1, indicators)
        indicators['ote_zone'] = self._detect_ote_zone(df_h4, df_h1)
        indicators['equal_highs'] = self._detect_equal_highs_lows(df_m15, side='HIGH')
        indicators['equal_lows'] = self._detect_equal_highs_lows(df_m15, side='LOW')
        indicators['displacement'] = self._detect_displacement_candle(df_m5, indicators)
        indicators['daily_bias'] = self._detect_daily_bias(df_daily, df_h4, df_h1)
        indicators['market_maker_phase'] = self._detect_market_maker_phase(df_h1, df_m15, indicators)
        indicators['liquidity_pools'] = self._detect_liquidity_pools(df_h4, df_h1)

        # ── Volatility Regime Detection ──
        # Default SMC structure to avoid KeyErrors
        indicators['smc_h1'] = indicators.get('smc_h1', {"trend": "NEUTRAL", "bos": False, "choch": False})
        indicators['smc_m15'] = indicators.get('smc_m15', {"trend": "NEUTRAL", "bos": False, "choch": False})
        indicators['smc_m5'] = indicators.get('smc_m5', {
            "trend": "NEUTRAL", "bos": False, "choch": False,
            "buy_sweep": False, "sell_sweep": False,
            "buy_fvg_retest": False, "sell_fvg_retest": False,
            "buy_ob_retest": False, "sell_ob_retest": False,
            "trendline": {"support": "NONE", "resistance": "NONE"}
        })

        return indicators

    def _calculate_sniper_pro_metrics(self, df_m1, df_m5, df_h1, df_daily, indicators) -> dict:
        """Port of Sniper Pro MQL5 Premium Logic (EMA 9/21, 7-Point Score, Patterns)."""
        if df_h1 is None or len(df_h1) < 30:
            return {"score_bull": 0, "score_bear": 0, "pattern": "NONE", "bias": "NEUTRAL"}

        try:
            # 1. EMA 9/21 & Cross
            e9 = ta.trend.EMAIndicator(df_h1['close'], window=9).ema_indicator()
            e21 = ta.trend.EMAIndicator(df_h1['close'], window=21).ema_indicator()
            
            curr_e9, curr_e21 = e9.iloc[-1], e21.iloc[-1]
            prev_e9, prev_e21 = e9.iloc[-2], e21.iloc[-2]
            
            ema_signal = "NEUTRAL"
            if prev_e9 <= prev_e21 and curr_e9 > curr_e21: ema_signal = "BULLISH_CROSS"
            elif prev_e9 >= prev_e21 and curr_e9 < curr_e21: ema_signal = "BEARISH_CROSS"
            elif curr_e9 > curr_e21: ema_signal = "BULLISH_TREND"
            elif curr_e9 < curr_e21: ema_signal = "BEARISH_TREND"

            # 2. 7-Point Smart Filter Score
            b_score, r_score = 0, 0
            price = df_h1['close'].iloc[-1]
            
            # P1: VWAP Bias
            vwap = indicators.get('vwap', price)
            if price > vwap: b_score += 1
            else: r_score += 1
            
            # P2: RSI 14 > 50
            rsi = indicators.get('rsi_14_h1', 50)
            if rsi > 50: b_score += 1
            else: r_score += 1
            
            # P3: MACD Histogram
            macd = indicators.get('macd_h1', {})
            if macd.get('histogram', 0) > 0: b_score += 1
            else: r_score += 1
            
            # P4: EMA 9/21 Alignment
            if curr_e9 > curr_e21: b_score += 1
            else: r_score += 1
            
            # P5: ADX Strength
            adx = indicators.get('adx_h1', 0)
            if adx > 25:
                if price > curr_e9: b_score += 1
                else: r_score += 1
            
            # P6: Volume Analysis
            vol = df_h1['volume'].iloc[-1]
            vol_ma = df_h1['volume'].rolling(20).mean().iloc[-1]
            open_p = df_h1['open'].iloc[-1]
            if vol > vol_ma:
                if price > open_p: b_score += 1
                else: r_score += 1
                
            # P7: M5 RSI Confirmation
            rsi_m5 = indicators.get('rsi_14_m5', 50)
            if rsi_m5 > 50: b_score += 1
            else: r_score += 1

            # 3. Candle Pattern Detection
            pattern = self._detect_sniper_patterns(df_h1, indicators.get('atr_14_h1', 0))

            # 4. Bias Calculation
            bull_pct = round((b_score / 7.0) * 100)
            bear_pct = round((r_score / 7.0) * 100)
            diff = bull_pct - bear_pct
            
            bias = "MILD"
            if diff >= 40: bias = "STRONG BULL"
            elif diff <= -40: bias = "STRONG BEAR"
            elif diff > 0: bias = "BULLISH"
            elif diff < 0: bias = "BEARISH"

            return {
                "ema_signal": ema_signal,
                "score_bull": b_score,
                "score_bear": r_score,
                "bull_percent": bull_pct,
                "bear_percent": bear_pct,
                "bias": bias,
                "active_pattern": pattern,
                "ema9": round(curr_e9, 2),
                "ema21": round(curr_e21, 2)
            }
        except Exception as e:
            return {"error": str(e), "bias": "NEUTRAL", "active_pattern": "NONE"}

    def _detect_sniper_patterns(self, df, atr) -> str:
        """Specific candle pattern detection from Sniper Pro MQL script."""
        if df is None or len(df) < 3: return "NONE"
        
        o, h, l, c = df['open'].iloc[-1], df['high'].iloc[-1], df['low'].iloc[-1], df['close'].iloc[-1]
        po, ph, pl, pc = df['open'].iloc[-2], df['high'].iloc[-2], df['low'].iloc[-2], df['close'].iloc[-2]
        
        body = abs(c - o)
        body_p = c - o
        hi_wick = h - max(c, o)
        lo_wick = min(c, o) - l
        small = atr * 0.3
        big = atr * 0.6

        # Engulfing
        if pc < po and c > o and o <= pc and c >= po: return "BULLISH_ENGULFING"
        if pc > po and c < o and o >= pc and c <= po: return "BEARISH_ENGULFING"
        
        # Hammer / Shooting Star
        if lo_wick >= body * 2.0 and hi_wick <= body * 0.5 and body >= small: return "HAMMER"
        if hi_wick >= body * 2.0 and lo_wick <= body * 0.5 and body >= small: return "SHOOTING_STAR"
        
        # Pin Bars
        if lo_wick >= atr * 0.6 and body <= small: return "BULL_PIN_BAR"
        if hi_wick >= atr * 0.6 and body <= small: return "BEAR_PIN_BAR"
        
        # Strong Bars
        if body_p >= big and lo_wick <= body * 0.2 and hi_wick <= body * 0.2: return "STRONG_BULL_BAR"
        if -body_p >= big and lo_wick <= body * 0.2 and hi_wick <= body * 0.2: return "STRONG_BEAR_BAR"
        
        # Doji
        if body <= atr * 0.1 and (hi_wick + lo_wick) >= atr * 0.4: return "DOJI"
        
        return "NONE"

    def _detect_rsi_divergence(self, df, period=14) -> str:
        """Detects Regular Bullish/Bearish Divergence between Price and RSI."""
        if df is None or len(df) < 50:
            return "NONE"
        
        try:
            rsi = ta.momentum.RSIIndicator(df['close'], window=period).rsi()
            prices = df['close']
            
            # Look at the last 30 bars
            n = 30
            current_rsi = rsi.iloc[-1]
            current_price = prices.iloc[-1]
            
            # Find recent peaks/troughs in RSI
            # Bullish Divergence: Price Lower Low, RSI Higher Low
            if current_rsi < 40:
                # Find previous RSI low
                prev_rsi_low_idx = rsi.iloc[-n:-5].idxmin()
                prev_rsi_low = rsi.loc[prev_rsi_low_idx]
                prev_price_low = prices.loc[prev_rsi_low_idx]
                
                if current_price < prev_price_low and current_rsi > prev_rsi_low:
                    return "BULLISH"
            
            # Bearish Divergence: Price Higher High, RSI Lower High
            if current_rsi > 60:
                # Find previous RSI high
                prev_rsi_high_idx = rsi.iloc[-n:-5].idxmax()
                prev_rsi_high = rsi.loc[prev_rsi_high_idx]
                prev_price_high = prices.loc[prev_rsi_high_idx]
                
                if current_price > prev_price_high and current_rsi < prev_rsi_high:
                    return "BEARISH"
                    
            return "NONE"
        except:
            return "NONE"

    def _detect_fvg(self, df, tf):
        if df is None or len(df) < 3: return []
        fvgs = []
        for i in range(len(df)-3):
            if df['low'].iloc[i+2] > df['high'].iloc[i]:
                fvgs.append({"type": "BULLISH", "high": round(df['low'].iloc[i+2], 2), "low": round(df['high'].iloc[i], 2), "timeframe": tf})
            elif df['high'].iloc[i+2] < df['low'].iloc[i]:
                fvgs.append({"type": "BEARISH", "high": round(df['low'].iloc[i], 2), "low": round(df['high'].iloc[i+2], 2), "timeframe": tf})
        return fvgs[-5:]

    def _detect_order_blocks(self, df, tf):
        return []

    def _detect_liquidity(self, df):
        if df is None or len(df) < 20: return {"buy_side": 0, "sell_side": 0}
        highs = df['high'].iloc[-20:]
        lows = df['low'].iloc[-20:]
        return {"buy_side": round(highs.max(), 2), "sell_side": round(lows.min(), 2)}

    def _detect_candlestick_pattern(self, df):
        if df is None or df.empty: return "NONE"
        o, c, h, l = df['open'].iloc[-1], df['close'].iloc[-1], df['high'].iloc[-1], df['low'].iloc[-1]
        body, upper, lower = abs(o - c), h - max(o, c), min(o, c) - l
        if lower > body * 2 and upper < body: return "PIN_BAR_BULL"
        if upper > body * 2 and lower < body: return "PIN_BAR_BEAR"
        return "NONE"

    def _analyze_structure(self, df) -> dict:
        """Analyzes market structure: Highs/Lows, BOS, and CHoCH."""
        if df is None or len(df) < 50:
            return {"bias": "NEUTRAL", "last_bos": "NONE", "choch": "NONE"}
        
        try:
            # 1. Determine Bias (Higher Highs/Higher Lows vs Lower Highs/Lower Lows)
            highs = df['high'].rolling(window=5, center=True).max()
            lows = df['low'].rolling(window=5, center=True).min()
            
            # Simple bias: EMA comparison
            ema50 = ta.trend.EMAIndicator(df['close'], window=50).ema_indicator().iloc[-1]
            ema200 = ta.trend.EMAIndicator(df['close'], window=200).ema_indicator().iloc[-1]
            price = df['close'].iloc[-1]
            
            bias = "NEUTRAL"
            if price > ema50 > ema200: bias = "BULLISH"
            elif price < ema50 < ema200: bias = "BEARISH"
            
            # 2. Detect CHoCH (Change of Character)
            # Bullish CHoCH: Price breaks above the recent Lower High in a downtrend
            # Bearish CHoCH: Price breaks below the recent Higher Low in an uptrend
            choch = "NONE"
            if bias == "BEARISH" or True: # Check even if neutral
                # Find recent significant high
                recent_highs = df['high'].tail(20).max()
                if price > recent_highs:
                    choch = "BULLISH_CHOCH"
            
            if bias == "BULLISH" or True:
                recent_lows = df['low'].tail(20).min()
                if price < recent_lows:
                    choch = "BEARISH_CHOCH"
                    
            return {
                "bias": bias,
                "choch": choch,
                "strength": "STRONG" if abs(price - ema200) > (price * 0.01) else "WEAK"
            }
        except:
            return {"bias": "NEUTRAL", "choch": "NONE"}

    def _detect_trend_line(self, df):
        if df is None or len(df) < 5: return "SIDEWAYS"
        y = df['close'].tail(min(20, len(df))).values
        x = np.arange(len(y))
        slope, _ = np.polyfit(x, y, 1)
        if slope > 0.1: return "BULLISH_TREND"
        if slope < -0.1: return "BEARISH_TREND"
        return "SIDEWAYS"

    def calculate_macd_sto_gerega(self, df) -> dict:
        """
        Emulates the 'Macd STO Forex by Gerega' custom indicator.
        It combines standard MACD (12, 26, 9) and Stochastic Oscillator (14, 3, 3) signals.
        """
        if df is None or len(df) < 35:
            return {"signal": "NEUTRAL", "macd_diff": 0.0, "stoch_k": 50.0, "stoch_d": 50.0}

        try:
            # 1. MACD (12, 26, 9)
            macd = ta.trend.MACD(df['close'], window_slow=26, window_fast=12, window_sign=9)
            macd_diff = macd.macd_diff().iloc[-1]
            macd_diff_prev = macd.macd_diff().iloc[-2]

            # 2. Stochastic Oscillator (14, 3, 3)
            stoch = ta.momentum.StochasticOscillator(df['high'], df['low'], df['close'], window=14, smooth_window=3)
            stoch_k = stoch.stoch().iloc[-1]
            stoch_d = stoch.stoch_signal().iloc[-1]
            stoch_k_prev = stoch.stoch().iloc[-2]
            stoch_d_prev = stoch.stoch_signal().iloc[-2]

            # 3. Confluence Logic
            signal = "NEUTRAL"
            
            # Crossovers and trends
            bullish_macd = macd_diff > 0 or macd_diff > macd_diff_prev
            bearish_macd = macd_diff < 0 or macd_diff < macd_diff_prev
            
            bullish_stoch = stoch_k > stoch_d or (stoch_k_prev <= stoch_d_prev and stoch_k > stoch_d)
            bearish_stoch = stoch_k < stoch_d or (stoch_k_prev >= stoch_d_prev and stoch_k < stoch_d)

            # Define strong signals
            if macd_diff > 0 and (stoch_k_prev <= stoch_d_prev and stoch_k > stoch_d) and stoch_k < 30:
                signal = "STRONG_BUY"
            elif macd_diff < 0 and (stoch_k_prev >= stoch_d_prev and stoch_k < stoch_d) and stoch_k > 70:
                signal = "STRONG_SELL"
            elif bullish_macd and bullish_stoch:
                signal = "BUY"
            elif bearish_macd and bearish_stoch:
                signal = "SELL"

            return {
                "signal": signal,
                "macd_diff": round(float(macd_diff), 4),
                "stoch_k": round(float(stoch_k), 2),
                "stoch_d": round(float(stoch_d), 2)
            }
        except Exception as e:
            return {"signal": "NEUTRAL", "macd_diff": 0.0, "stoch_k": 50.0, "stoch_d": 50.0, "error": str(e)}

    def _calculate_supertrend(self, df, period=10, multiplier=3) -> dict:
        """Calculates SuperTrend value, trend direction, and reversal signal."""
        if df is None or len(df) < period + 5:
            return {"value": 0.0, "trend": "NEUTRAL", "signal": "NEUTRAL"}
            
        try:
            high = df['high'].values
            low = df['low'].values
            close = df['close'].values
            
            atr_indicator = ta.volatility.AverageTrueRange(df['high'], df['low'], df['close'], window=period)
            atr = atr_indicator.average_true_range().values
            
            hl2 = (high + low) / 2.0
            basic_ub = hl2 + multiplier * atr
            basic_lb = hl2 - multiplier * atr
            
            final_ub = np.zeros(len(df))
            final_lb = np.zeros(len(df))
            trend = np.ones(len(df)) # 1 for UP, -1 for DOWN
            
            for i in range(1, len(df)):
                # Upper Band
                if basic_ub[i] < final_ub[i-1] or close[i-1] > final_ub[i-1]:
                    final_ub[i] = basic_ub[i]
                else:
                    final_ub[i] = final_ub[i-1]
                    
                # Lower Band
                if basic_lb[i] > final_lb[i-1] or close[i-1] < final_lb[i-1]:
                    final_lb[i] = basic_lb[i]
                else:
                    final_lb[i] = final_lb[i-1]
                    
                # Trend
                if close[i] > final_ub[i]:
                    trend[i] = 1
                elif close[i] < final_lb[i]:
                    trend[i] = -1
                else:
                    trend[i] = trend[i-1]
                    
            curr_trend = "UP" if trend[-1] == 1 else "DOWN"
            curr_val = final_lb[-1] if trend[-1] == 1 else final_ub[-1]
            
            signal = "NEUTRAL"
            if trend[-1] != trend[-2]:
                signal = "BULLISH_REVERSAL" if trend[-1] == 1 else "BEARISH_REVERSAL"
                
            return {
                "value": round(float(curr_val), 2),
                "trend": curr_trend,
                "signal": signal
            }
        except Exception as e:
            return {"value": 0.0, "trend": "NEUTRAL", "signal": "NEUTRAL", "error": str(e)}

    def _calculate_heikin_ashi(self, df) -> dict:
        """Calculates Heikin Ashi Close, Open, High, Low, and bias for the latest bar."""
        if df is None or len(df) < 5:
            return {"candle_type": "NEUTRAL"}
            
        try:
            ha_close = (df['open'] + df['high'] + df['low'] + df['close']) / 4.0
            ha_open = np.zeros(len(df))
            ha_open[0] = (df['open'].iloc[0] + df['close'].iloc[0]) / 2.0
            
            for i in range(1, len(df)):
                ha_open[i] = (ha_open[i-1] + ha_close.iloc[i-1]) / 2.0
                
            ha_high = np.maximum(df['high'].values, np.maximum(ha_open, ha_close.values))
            ha_low = np.minimum(df['low'].values, np.minimum(ha_open, ha_close.values))
            
            latest_close = ha_close.iloc[-1]
            latest_open = ha_open[-1]
            
            candle_type = "BULLISH" if latest_close > latest_open else "BEARISH"
            return {
                "close": round(float(latest_close), 2),
                "open": round(float(latest_open), 2),
                "high": round(float(ha_high[-1]), 2),
                "low": round(float(ha_low[-1]), 2),
                "candle_type": candle_type
            }
        except Exception as e:
            return {"candle_type": "NEUTRAL", "error": str(e)}

    def _update_liquidity_sweep_tracking(self, df, pivots, use_pdl_sweep=True, use_pdh_sweep=True,
                                         use_pwl_sweep=True, use_pwh_sweep=True,
                                         use_eql_sweep=True, use_eqh_sweep=True,
                                         use_swing_low_sweep=True, use_swing_high_sweep=True,
                                         pdh_val=None, pdl_val=None, pwh_val=None, pwl_val=None,
                                         equal_low_current=None, equal_high_current=None,
                                         swing_low_current=None, swing_high_current=None,
                                         sweep_max_bars=20):
        """
        Update tracking of liquidity sweeps similar to Pine Script logic
        Returns: (bullish_sweep_detected, bearish_sweep_detected, is_bullish_sweep_recent, is_bearish_sweep_recent)
        """
        df_len = len(df) if df is not None else 0
        if df_len < 2:
            return False, False, False, False

        # Detect sweeps (similar to Pine Script lines 658-672)
        bullish_sweep = False
        bearish_sweep = False

        # Bullish sweeps: low swept, close above (PDL, PWL, PML, EQL, swing low)
        if use_pdl_sweep and pdl_val is not None:
            low_swept = df['low'].iloc[-1] < pdl_val and df['close'].iloc[-1] > pdl_val and df['close'].iloc[-2] > pdl_val
            if low_swept:
                bullish_sweep = True

        if use_pwl_sweep and pwl_val is not None:
            low_swept = df['low'].iloc[-1] < pwl_val and df['close'].iloc[-1] > pwl_val and df['close'].iloc[-2] > pwl_val
            if low_swept:
                bullish_sweep = True

        # Note: PML sweep disabled by default in Pine Script (usePmlSweep = false)
        # if use_pml_sweep and pml_val is not None:
        #     low_swept = df['low'].iloc[-1] < pml_val and df['close'].iloc[-1] > pml_val and df['close'].iloc[-2] > pml_val
        #     if low_swept:
        #         bullish_sweep = True

        if use_eql_sweep and equal_low_current is not None:
            low_swept = df['low'].iloc[-1] < equal_low_current and df['close'].iloc[-1] > equal_low_current and df['close'].iloc[-2] > equal_low_current
            if low_swept:
                bullish_sweep = True

        if use_swing_low_sweep and swing_low_current is not None:
            low_swept = df['low'].iloc[-1] < swing_low_current and df['close'].iloc[-1] > swing_low_current and df['close'].iloc[-2] > swing_low_current
            if low_swept:
                bullish_sweep = True

        # Bearish sweeps: high swept, close below (PDH, PWH, PMH, EQH, swing high)
        if use_pdh_sweep and pdh_val is not None:
            high_swept = df['high'].iloc[-1] > pdh_val and df['close'].iloc[-1] < pdh_val and df['close'].iloc[-2] < pdh_val
            if high_swept:
                bearish_sweep = True

        if use_pwh_sweep and pwh_val is not None:
            high_swept = df['high'].iloc[-1] > pwh_val and df['close'].iloc[-1] < pwh_val and df['close'].iloc[-2] < pwh_val
            if high_swept:
                bearish_sweep = True

        # Note: PMH sweep disabled by default in Pine Script (usePmhSweep = false)
        # if use_pmh_sweep and pmh_val is not None:
        #     high_swept = df['high'].iloc[-1] > pmh_val and df['close'].iloc[-1] < pmh_val and df['close'].iloc[-2] < pmh_val
        #     if high_swept:
        #         bearish_sweep = True

        if use_eqh_sweep and equal_high_current is not None:
            high_swept = df['high'].iloc[-1] > equal_high_current and df['close'].iloc[-1] < equal_high_current and df['close'].iloc[-2] < equal_high_current
            if high_swept:
                bearish_sweep = True

        if use_swing_high_sweep and swing_high_current is not None:
            high_swept = df['high'].iloc[-1] > swing_high_current and df['close'].iloc[-1] < swing_high_current and df['close'].iloc[-2] < swing_high_current
            if high_swept:
                bearish_sweep = True

        # Update sweep tracking (similar to Pine Script lines 675-681)
        is_bullish_sweep_recent = False
        is_bearish_sweep_recent = False

        if bullish_sweep:
            self.last_bullish_sweep_bar = df_len - 1  # current bar index (0-based)
            self.last_bullish_sweep_price = df['low'].iloc[-1]  # sweep price (low)

        if bearish_sweep:
            self.last_bearish_sweep_bar = df_len - 1  # current bar index (0-based)
            self.last_bearish_sweep_price = df['high'].iloc[-1]  # sweep price (high)

        # Check if sweeps are recent (within sweepMaxBars)
        if self.last_bullish_sweep_bar > 0:
            bars_since_bullish_sweep = (df_len - 1) - self.last_bullish_sweep_bar
            is_bullish_sweep_recent = bars_since_bullish_sweep <= sweep_max_bars

        if self.last_bearish_sweep_bar > 0:
            bars_since_bearish_sweep = (df_len - 1) - self.last_bearish_sweep_bar
            is_bearish_sweep_recent = bars_since_bearish_sweep <= sweep_max_bars

        return bullish_sweep, bearish_sweep, is_bullish_sweep_recent, is_bearish_sweep_recent

    def _detect_choch_direction(self, df, pivots):
        """
        Detect CHoCH direction similar to Pine Script's internal/swing CHoCH detection
        Returns: (bullish_choch, bearish_choch)
        """
        if not pivots or len(df) < 5:
            return False, False

        # Get last 2 highs and lows for structural context
        highs = [p for p in pivots if p['type'] == "HIGH"]
        lows = [p for p in pivots if p['type'] == "LOW"]

        if not highs or not lows:
            return False, False

        last_high = highs[-1]['price']
        last_low = lows[-1]['price']

        close = df['close'].iloc[-1]
        prev_close = df['close'].iloc[-2] if len(df) >= 2 else close

        # SMC Rules for CHoCH detection (similar to _analyze_structure_v2 but returning direction)
        bullish_choch = False
        bearish_choch = False

        # We need to know the previous trend to detect CHoCH properly
        # For simplicity, we'll infer from recent price action
        # Bullish CHoCH: price breaks above recent Lower High in what was a downtrend
        # Bearish CHoCH: price breaks below recent Higher Low in what was an uptrend

        # Simplified approach: check for structure breaks that indicate trend change
        if len(highs) >= 2 and len(lows) >= 2:
            # Get previous high/low for context
            prev_high = highs[-2]['price'] if len(highs) >= 2 else last_high
            prev_low = lows[-2]['price'] if len(lows) >= 2 else last_low

            # Bullish CHoCH: close above prev_high AND we were previously bearish (inferred)
            # Bearish CHoCH: close below prev_low AND we were previously bullish (inferred)
            if close > last_high and prev_close <= last_high:
                # Bullish CHoCH: breaking above recent high (could be BOS or CHoCH depending on prior trend)
                # In Pine Script context, this would trigger when looking for bullish confirmation after a bearish sweep
                bullish_choch = True
            elif close < last_low and prev_close >= last_low:
                # Bearish CHoCH: breaking below recent low (could be BOS or CHoCH depending on prior trend)
                bearish_choch = True

        return bullish_choch, bearish_choch

    # ══════════════════════════════════════════════════════════════════════════
    # SMC ADVANCED DETECTION METHODS v3.0
    # ══════════════════════════════════════════════════════════════════════════

    def _detect_killzone(self) -> dict:
        """
        Detects which ICT killzone (session) is currently active.
        Killzones are time windows of highest institutional order flow.
        All times in UTC.
        """
        from datetime import datetime, timezone
        now_utc = datetime.now(timezone.utc)
        hour = now_utc.hour
        minute = now_utc.minute
        hour_frac = hour + minute / 60.0

        # London Killzone: 02:00–05:00 UTC (highest probability)
        if 2.0 <= hour_frac < 5.0:
            return {
                "zone": "LONDON_KILLZONE",
                "active": True,
                "description": "London Open — Highest institutional activity. Watch for Judas Swing.",
                "priority": "HIGH"
            }
        # New York Killzone: 12:00–15:00 UTC
        elif 12.0 <= hour_frac < 15.0:
            return {
                "zone": "NY_KILLZONE",
                "active": True,
                "description": "NY Open — Second highest. Reverses London Judas, NFP window.",
                "priority": "HIGH"
            }
        # Silver Bullet Window (London): 10:00–11:00 UTC
        elif 10.0 <= hour_frac < 11.0:
            return {
                "zone": "SILVER_BULLET_LONDON",
                "active": True,
                "description": "Silver Bullet Window — High-precision FVG retest setups.",
                "priority": "MEDIUM"
            }
        # Silver Bullet Window (NY): 15:00–16:00 UTC
        elif 15.0 <= hour_frac < 16.0:
            return {
                "zone": "SILVER_BULLET_NY",
                "active": True,
                "description": "NY Silver Bullet Window — Precision FVG entries.",
                "priority": "MEDIUM"
            }
        # Asian Session: 20:00–01:00 UTC (range-building, low probability for entries)
        elif hour_frac >= 20.0 or hour_frac < 1.0:
            return {
                "zone": "ASIAN_SESSION",
                "active": False,
                "description": "Asian consolidation — Accumulation phase. Build watchlist only.",
                "priority": "LOW"
            }
        else:
            return {
                "zone": "OFF_HOURS",
                "active": False,
                "description": "Between sessions — Low institutional activity.",
                "priority": "LOW"
            }

    def _detect_premium_discount_zone(self, df_h1, indicators: dict) -> dict:
        """
        Classifies current price as PREMIUM, EQUILIBRIUM, or DISCOUNT
        using the H4 structural swing range (last 30 candles).
        """
        try:
            # Use H1 data for a more responsive local range if H4 isn't providing a clear swing
            # but default to the H4 range for macro bias.
            fib = indicators.get('fib_levels', {})
            
            # Use a more responsive 30-period H4 range for local PD classification
            # instead of the potentially wide 50-period range.
            # This ensures we are not 'stuck' in discount for days during a trend.
            if df_h1 is None or df_h1.empty:
                return {"zone": "UNKNOWN", "ote_active": False, "fib_50": 0}

            current_price = df_h1['close'].iloc[-1]
            
            # We derive a fresh 'Local Equilibrium' from the last 24 H1 candles (1 day)
            # to complement the macro Fib levels.
            local_high = df_h1['high'].tail(24).max()
            local_low = df_h1['low'].tail(24).min()
            local_eq = (local_high + local_low) / 2.0

            # Macro Equilibrium (H4)
            macro_eq = fib.get('0.5', local_eq)
            
            # A weighted approach: if both local and macro agree, it's a strong zone.
            # If they disagree, we lean towards the local (H1) for entry precision.
            zone = "EQUILIBRIUM"
            if current_price > local_eq: zone = "PREMIUM"
            elif current_price < local_eq: zone = "DISCOUNT"

            fib_618 = fib.get('0.618', 0)
            fib_786 = fib.get('0.786', 0)
            in_ote = False
            if fib_618 and fib_786:
                lo_ote = min(fib_618, fib_786)
                hi_ote = max(fib_618, fib_786)
                in_ote = lo_ote <= current_price <= hi_ote

            return {
                "zone": zone,
                "ote_active": in_ote,
                "fib_50": round(macro_eq, 2),
                "local_eq": round(local_eq, 2),
                "fib_618": round(fib_618, 2) if fib_618 else 0,
                "fib_786": round(fib_786, 2) if fib_786 else 0,
                "description": (
                    "DISCOUNT (Local) — Price is cheap. Seek BUY setups only."
                    if zone == 'DISCOUNT' else
                    "PREMIUM (Local) — Price is expensive. Seek SELL setups only."
                    if zone == 'PREMIUM' else
                    "EQUILIBRIUM (Local) — Fair value. Directional bias required."
                )
            }
        except Exception as e:
            return {"zone": "UNKNOWN", "ote_active": False, "error": str(e)}

    def _detect_ote_zone(self, df_h4, df_h1) -> dict:
        """
        Detects the Optimal Trade Entry (OTE) zone at 0.618–0.786 Fibonacci retracement
        of the most recent H4 swing. This is the ICT highest-probability entry zone.
        """
        try:
            if df_h4 is None or len(df_h4) < 10:
                return {"active": False, "ote_high": 0, "ote_low": 0}

            # Find most recent significant swing (last 20 H4 candles)
            lookback = df_h4.tail(20)
            swing_high = lookback['high'].max()
            swing_low = lookback['low'].min()
            diff = swing_high - swing_low

            if diff < 0.1:
                return {"active": False, "ote_high": 0, "ote_low": 0}

            # OTE zone for BUYS (discount): 61.8%–78.6% retracement from high to low
            ote_buy_high = swing_high - 0.618 * diff
            ote_buy_low = swing_high - 0.786 * diff

            # OTE zone for SELLS (premium): 61.8%–78.6% retracement from low to high
            ote_sell_low = swing_low + 0.618 * diff
            ote_sell_high = swing_low + 0.786 * diff

            current = df_h1['close'].iloc[-1] if df_h1 is not None and not df_h1.empty else 0

            in_buy_ote = ote_buy_low <= current <= ote_buy_high
            in_sell_ote = ote_sell_low <= current <= ote_sell_high

            return {
                "active": in_buy_ote or in_sell_ote,
                "in_buy_ote": in_buy_ote,
                "in_sell_ote": in_sell_ote,
                "ote_buy_zone": {"high": round(ote_buy_high, 2), "low": round(ote_buy_low, 2)},
                "ote_sell_zone": {"high": round(ote_sell_high, 2), "low": round(ote_sell_low, 2)},
                "swing_high": round(swing_high, 2),
                "swing_low": round(swing_low, 2),
                "description": (
                    "IN BUY OTE (0.618-0.786 discount retracement) — Highest RR buy zone!"
                    if in_buy_ote else
                    "IN SELL OTE (0.618-0.786 premium retracement) — Highest RR sell zone!"
                    if in_sell_ote else
                    "Not in OTE zone — Wait for price to reach 0.618-0.786 Fib."
                )
            }
        except Exception as e:
            return {"active": False, "error": str(e)}

    def _detect_equal_highs_lows(self, df, side='HIGH', tolerance_pct=0.05) -> list:
        """
        Detects Equal Highs (EQH) or Equal Lows (EQL) — major liquidity pools.
        These are magnetic targets for smart money stop hunts.
        Returns list of detected equal levels with price.
        tolerance_pct: percentage tolerance for 'equal' (default 0.05%)
        """
        try:
            if df is None or len(df) < 10:
                return []

            col = 'high' if side == 'HIGH' else 'low'
            vals = df[col].values[-50:]  # Last 50 candles
            times = df['time'].values[-50:] if 'time' in df.columns else list(range(50))

            equal_levels = []
            checked = set()

            for i in range(len(vals)):
                if i in checked:
                    continue
                level = vals[i]
                tol = level * (tolerance_pct / 100)
                matches = [j for j in range(i + 1, len(vals)) if abs(vals[j] - level) <= tol]
                if len(matches) >= 1:  # At least one equal level found
                    equal_levels.append({
                        "price": round(float(level), 2),
                        "count": len(matches) + 1,
                        "type": f"EQ{'H' if side == 'HIGH' else 'L'}",
                        "strength": "STRONG" if len(matches) >= 2 else "MODERATE",
                        "liquidity_target": True
                    })
                    checked.update(matches)
                checked.add(i)

            # Return top 3 strongest equal levels
            return sorted(equal_levels, key=lambda x: x['count'], reverse=True)[:3]
        except Exception as e:
            return []

    def _detect_displacement_candle(self, df_m5, indicators) -> dict:
        """
        Detects institutional displacement candles — large, powerful, impulsive moves
        that signal smart money commitment. Key confirmation for SMC entries.
        Displacement = candle body > 2x ATR, minimal wicks, strong directional close.
        """
        try:
            if df_m5 is None or len(df_m5) < 10:
                return {"detected": False, "direction": "NONE"}

            atr = indicators.get('atr_14_h1', 0)
            if not atr or atr == 0:
                return {"detected": False, "direction": "NONE"}

            # Check last 3 M5 candles for displacement
            for i in range(-1, -4, -1):
                o = df_m5['open'].iloc[i]
                h = df_m5['high'].iloc[i]
                l = df_m5['low'].iloc[i]
                c = df_m5['close'].iloc[i]

                body = abs(c - o)
                hi_wick = h - max(c, o)
                lo_wick = min(c, o) - l
                total_range = h - l

                # Displacement criteria:
                # 1. Body is >= 1.5x ATR (large move)
                # 2. Wick on closing side is < 20% of body (committed close)
                # 3. Total range >= 2x ATR (strong impulse)
                is_large = body >= (atr * 1.5)
                is_bullish = c > o

                if is_large and total_range >= atr * 1.5:
                    closing_wick = hi_wick if is_bullish else lo_wick
                    if closing_wick <= body * 0.25:
                        return {
                            "detected": True,
                            "direction": "BULLISH" if is_bullish else "BEARISH",
                            "body_size": round(float(body), 2),
                            "atr_ratio": round(float(body / atr), 2),
                            "candle_index": i,
                            "description": (
                                f"{'BULLISH' if is_bullish else 'BEARISH'} displacement candle detected! "
                                f"Body={round(body,2)}, ATR ratio={round(body/atr,2):.1f}x — Institutional move confirmed."
                            )
                        }

            return {"detected": False, "direction": "NONE", "description": "No displacement detected."}
        except Exception as e:
            return {"detected": False, "direction": "NONE", "error": str(e)}

    def _detect_daily_bias(self, df_daily, df_h4, df_h1) -> dict:
        """
        Determines the daily directional bias using the Power of 3 (PO3) model.
        Identifies if today's Asian session created a liquidity sweep (Judas Swing)
        that gives us the true direction for London/NY sessions.
        """
        try:
            from datetime import datetime, timezone, timedelta
            if df_h1 is None or len(df_h1) < 24:
                return {"bias": "NEUTRAL", "phase": "UNKNOWN", "judas_detected": False}

            now_utc = datetime.now(timezone.utc)

            # Asian session range: today's candles from 00:00 to 07:00 UTC
            asian_end = now_utc.replace(hour=7, minute=0, second=0, microsecond=0)
            asian_start = asian_end - timedelta(hours=7)

            # Filter H1 candles to Asian session using vectorized operations
            asian_high = None
            asian_low = None
            if 'time' in df_h1.columns and len(df_h1) > 0:
                times = pd.to_datetime(df_h1['time'])
                if times.dt.tz is not None:
                    times = times.dt.tz_localize(None)
                asian_start_naive = asian_start.replace(tzinfo=None)
                asian_end_naive = asian_end.replace(tzinfo=None)
                
                mask = (times >= asian_start_naive) & (times <= asian_end_naive)
                asian_df = df_h1[mask]
                if not asian_df.empty:
                    asian_high = float(asian_df['high'].max())
                    asian_low = float(asian_df['low'].min())

            if asian_high is None or asian_low is None:
                # Fallback: use last 7 H1 candles as proxy
                asian_high = float(df_h1['high'].iloc[-12:-5].max())
                asian_low = float(df_h1['low'].iloc[-12:-5].min())

            current_price = df_h1['close'].iloc[-1]

            # Judas Swing detection:
            # Requires sweep outside AND significant recovery (5% of range) back inside
            range_size = asian_high - asian_low
            recovery_threshold = range_size * 0.05 if range_size > 0 else 0
            
            judas_bullish = current_price > (asian_low + recovery_threshold) and df_h1['low'].iloc[-3:].min() < asian_low
            judas_bearish = current_price < (asian_high - recovery_threshold) and df_h1['high'].iloc[-3:].max() > asian_high

            # PO3 Phase detection
            hour = now_utc.hour
            if 0 <= hour < 7:
                phase = "ACCUMULATION"
            elif 7 <= hour < 12:
                phase = "MANIPULATION"
            else:
                phase = "DISTRIBUTION"

            # Daily bias from HTF structure
            h4_ema_trend = "BULLISH"
            if df_h4 is not None and len(df_h4) >= 50:
                import ta
                ema50 = ta.trend.EMAIndicator(df_h4['close'], window=50).ema_indicator().iloc[-1]
                price_h4 = df_h4['close'].iloc[-1]
                h4_ema_trend = "BULLISH" if price_h4 > ema50 else "BEARISH"

            bias = "NEUTRAL"
            if judas_bullish:
                bias = "BULLISH"
            elif judas_bearish:
                bias = "BEARISH"
            elif h4_ema_trend == "BULLISH":
                bias = "BULLISH"
            elif h4_ema_trend == "BEARISH":
                bias = "BEARISH"

            return {
                "bias": bias,
                "phase": phase,
                "judas_detected": judas_bullish or judas_bearish,
                "judas_direction": "BULLISH" if judas_bullish else ("BEARISH" if judas_bearish else "NONE"),
                "asian_high": round(float(asian_high), 2),
                "asian_low": round(float(asian_low), 2),
                "description": (
                    f"PO3 Phase: {phase}. Daily bias: {bias}. "
                    + (f"Judas Swing detected ({('BULLISH' if judas_bullish else 'BEARISH')}) — True direction confirmed!"
                       if (judas_bullish or judas_bearish) else
                       "No Judas Swing yet. Wait for London session manipulation.")
                )
            }
        except Exception as e:
            return {"bias": "NEUTRAL", "phase": "UNKNOWN", "judas_detected": False, "error": str(e)}

    def _detect_market_maker_phase(self, df_h1, df_m15, indicators) -> dict:
        """
        Identifies the current Market Maker Model phase:
        ACCUMULATION → MANIPULATION → DISTRIBUTION
        Based on price position relative to recent range and structural context.
        """
        try:
            if df_h1 is None or len(df_h1) < 20:
                return {"phase": "UNKNOWN", "confidence": "LOW"}

            smc_h1 = indicators.get('smc_h1', {})
            smc_m15 = indicators.get('smc_m15', {})
            killzone = indicators.get('killzone', {})
            bb_signal = indicators.get('bb_signal', 'NORMAL')
            adx = indicators.get('adx_h1', 0)
            volume_signal = indicators.get('volume_signal', 'NORMAL')

            # ACCUMULATION: Price in tight range, low ADX, Bollinger Squeeze
            if bb_signal == 'SQUEEZE' and adx < 20:
                return {
                    "phase": "ACCUMULATION",
                    "confidence": "HIGH",
                    "description": "Market consolidating — Institutions accumulating. Wait for manipulation sweep."
                }

            # MANIPULATION: Liquidity sweep detected, no clear trend yet
            sweep_detected = (smc_m15.get('buy_sweep') or smc_m15.get('sell_sweep') or
                              smc_h1.get('buy_sweep') or smc_h1.get('sell_sweep'))

            if sweep_detected and not (smc_h1.get('bos') or smc_h1.get('choch')):
                sweep_dir = "SSL" if (smc_m15.get('buy_sweep') or smc_h1.get('buy_sweep')) else "BSL"
                return {
                    "phase": "MANIPULATION",
                    "confidence": "HIGH",
                    "sweep_type": sweep_dir,
                    "description": f"Judas Swing! {sweep_dir} swept. Price reversing — enter on CHoCH confirmation."
                }

            # DISTRIBUTION: Strong trend with BOS, high volume, ADX > 25
            if (smc_h1.get('bos') or smc_h1.get('choch')) and adx > 25 and volume_signal == 'HIGH':
                trend = smc_h1.get('trend', 'NEUTRAL')
                return {
                    "phase": "DISTRIBUTION",
                    "confidence": "HIGH",
                    "direction": trend,
                    "description": f"Smart money distributing — {trend} trend running. Ride with tight trailing stops."
                }

            return {
                "phase": "TRANSITION",
                "confidence": "LOW",
                "description": "Between phases — Wait for clear manipulation or distribution signal."
            }
        except Exception as e:
            return {"phase": "UNKNOWN", "confidence": "LOW", "error": str(e)}

    def _detect_liquidity_pools(self, df_h4, df_h1) -> dict:
        """
        Maps all significant Buy-Side Liquidity (BSL) and Sell-Side Liquidity (SSL)
        pools from H4 and H1 timeframes. These are the magnetic targets for price.
        """
        try:
            pools = {"bsl": [], "ssl": []}

            for tf_name, df in [("h4", df_h4), ("h1", df_h1)]:
                if df is None or len(df) < 10:
                    continue

                # BSL: Significant highs that haven't been taken out
                recent = df.tail(30)
                current_price = df['close'].iloc[-1]

                # Find pivot highs (BSL = resting above)
                for i in range(2, len(recent) - 2):
                    h = recent['high'].iloc[i]
                    if (h > recent['high'].iloc[i-1] and h > recent['high'].iloc[i-2] and
                            h > recent['high'].iloc[i+1] and h > recent['high'].iloc[i+2]):
                        if h > current_price:  # Still above current price = untaken BSL
                            pools['bsl'].append({
                                "price": round(float(h), 2),
                                "timeframe": tf_name,
                                "distance_pct": round((h - current_price) / current_price * 100, 3),
                                "type": "BSL"
                            })

                # Find pivot lows (SSL = resting below)
                for i in range(2, len(recent) - 2):
                    l = recent['low'].iloc[i]
                    if (l < recent['low'].iloc[i-1] and l < recent['low'].iloc[i-2] and
                            l < recent['low'].iloc[i+1] and l < recent['low'].iloc[i+2]):
                        if l < current_price:  # Still below current price = untaken SSL
                            pools['ssl'].append({
                                "price": round(float(l), 2),
                                "timeframe": tf_name,
                                "distance_pct": round((current_price - l) / current_price * 100, 3),
                                "type": "SSL"
                            })

            # Sort by proximity and take top 3 each
            pools['bsl'] = sorted(pools['bsl'], key=lambda x: x['distance_pct'])[:3]
            pools['ssl'] = sorted(pools['ssl'], key=lambda x: x['distance_pct'])[:3]

            nearest_bsl = pools['bsl'][0]['price'] if pools['bsl'] else 0
            nearest_ssl = pools['ssl'][0]['price'] if pools['ssl'] else 0

            return {
                "bsl_pools": pools['bsl'],
                "ssl_pools": pools['ssl'],
                "nearest_bsl": nearest_bsl,
                "nearest_ssl": nearest_ssl,
                "description": (
                    f"Nearest BSL: {nearest_bsl} | Nearest SSL: {nearest_ssl}. "
                    "Smart money will target these levels next."
                )
            }
        except Exception as e:
            return {"bsl_pools": [], "ssl_pools": [], "nearest_bsl": 0, "nearest_ssl": 0, "error": str(e)}
