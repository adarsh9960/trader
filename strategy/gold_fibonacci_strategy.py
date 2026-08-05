import ta
import pandas as pd
import numpy as np
import MetaTrader5 as mt5
import config
from utils.logger import log_info, log_error, log_warning
from strategy.gold_ai_strategy import GoldAiStrategy, _safe_float, _detect_choch

class GoldFibonacciStrategy(GoldAiStrategy):
    """
    Unified H4 Fibonacci Optimal Trade Entry (OTE) & LTF SMC Confirmation Strategy.
    Inherits robust structural and POI tracking logic from GoldAiStrategy.
    """
    def __init__(self, mt5_connector):
        super().__init__(mt5_connector)
        # Dictionary to track which entries have been executed for each unique swing (keyed by swing end_time)
        self.traded_swings = {} 

    def _ltf_choch_confirmed(self, df: pd.DataFrame, direction: str) -> bool:
        """Safely check if there is a lower timeframe CHoCH."""
        if df is None or not isinstance(df, pd.DataFrame) or df.empty:
            return False
        return _detect_choch(df, pivot_len=3, direction=direction)

    def _detect_swings(self, df, strength=5):
        """Detects swing highs and swing lows."""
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

    def _find_latest_impulsive_swing(self, df, pivots, atr):
        """Finds the latest swing (HIGH to LOW or LOW to HIGH) that is impulsive."""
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

    def calculate_signal(self, symbol, price_data, indicators=None, news_context=None) -> dict:
        df_h4 = price_data.get("h4")
        if df_h4 is None or len(df_h4) < 50:
            log_warning("GoldFibonacciStrategy: Insufficient H4 data.")
            return {"decision": "HOLD", "reasoning_summary": "Insufficient H4 candles."}
            
        df_m1 = price_data.get("m1")
        df_m5 = price_data.get("m5")
        df_h1 = price_data.get("h1")
        if df_m1 is None or len(df_m1) == 0:
            current_price = df_h4['close'].iloc[-1]
        else:
            current_price = df_m1['close'].iloc[-1]
            
        atr_indicator = ta.volatility.AverageTrueRange(df_h4['high'], df_h4['low'], df_h4['close'], window=14)
        atr_h4 = atr_indicator.average_true_range().iloc[-1]
        
        pivots = self._detect_swings(df_h4, strength=getattr(config, "FIB_SWING_STRENGTH", 5))
        swing = self._find_latest_impulsive_swing(df_h4, pivots, atr_h4)
        
        if not swing:
            return {
                "decision": "HOLD",
                "smc_score": 0,
                "reasoning_summary": f"No recent H4 impulsive swings detected."
            }
            
        direction = swing["direction"]
        low = swing["swing_low"]
        high = swing["swing_high"]
        diff = high - low
        swing_id = str(swing["end_time"])
        
        # Initialize swing tracking if not present
        if swing_id not in self.traded_swings:
            self.traded_swings[swing_id] = {"entry_1": False, "entry_2": False}
            
        # Calculate custom Fibonacci levels
        if direction == "BULLISH":
            fib_07 = high - 0.7 * diff
            fib_0786 = high - 0.786 * diff
        else:
            fib_07 = low + 0.7 * diff
            fib_0786 = low + 0.786 * diff
            
        open_positions = self.mt5.get_open_positions(symbol, only_bot_trades=True)
        bot_buys = [p for p in open_positions if p["direction"] == "BUY"]
        bot_sells = [p for p in open_positions if p["direction"] == "SELL"]
        
        indicators = indicators or {}
        smc_m5 = indicators.get("smc_m5", {})
        smc_m1 = indicators.get("smc_m1", {})
        
        atr = _safe_float(indicators.get("atr_14_m1", indicators.get("atr_14_m5", indicators.get("atr_14_h1", 2.0))), 2.0)
        
        # ── LTF Confirmations (SMC, BOS, CHOCH, FVG, OB, sweeps) ──
        # 1. Lower timeframe Change of Character (CHoCH)
        choch_confirmed = False
        if direction == "BULLISH":
            choch_confirmed = (
                self._ltf_choch_confirmed(df_m1, "BULLISH") or 
                self._ltf_choch_confirmed(df_m5, "BULLISH") or
                smc_m1.get("choch") == "BULLISH" or
                smc_m5.get("choch") == "BULLISH"
            )
        else:
            choch_confirmed = (
                self._ltf_choch_confirmed(df_m1, "BEARISH") or 
                self._ltf_choch_confirmed(df_m5, "BEARISH") or
                smc_m1.get("choch") == "BEARISH" or
                smc_m5.get("choch") == "BEARISH"
            )
            
        # 2. Liquidity Sweep
        sweep_confirmed = False
        if direction == "BULLISH":
            sweep_confirmed = (
                smc_m5.get("buy_sweep", False) or 
                smc_m1.get("buy_sweep", False) or
                self._check_bos_sweep(df_m1, smc_m1) == "SSL_SWEEP" or
                self._check_bos_sweep(df_m5, smc_m5) == "SSL_SWEEP"
            )
        else:
            sweep_confirmed = (
                smc_m5.get("sell_sweep", False) or 
                smc_m1.get("sell_sweep", False) or
                self._check_bos_sweep(df_m1, smc_m1) == "BSL_SWEEP" or
                self._check_bos_sweep(df_m5, smc_m5) == "BSL_SWEEP"
            )
            
        # 3. POI Tap (Order Block or FVG)
        poi_top, poi_bottom, poi_type = self._find_poi_entry(df_m1, "BUY" if direction == "BULLISH" else "SELL", atr)
        price_at_poi = False
        if poi_top:
            price_at_poi = self._price_tapping_poi(df_m1, poi_top, poi_bottom, "BUY" if direction == "BULLISH" else "SELL", atr)
        if not price_at_poi and df_m5 is not None:
            # Check M5 POI tap
            poi_top_m5, poi_bottom_m5, poi_type_m5 = self._find_poi_entry(df_m5, "BUY" if direction == "BULLISH" else "SELL", atr)
            if poi_top_m5:
                price_at_poi = self._price_tapping_poi(df_m5, poi_top_m5, poi_bottom_m5, "BUY" if direction == "BULLISH" else "SELL", atr)
                if price_at_poi:
                    poi_type = poi_type_m5
                    poi_top, poi_bottom = poi_top_m5, poi_bottom_m5

        # Check if we have at least one valid confirmation
        has_confirmation = choch_confirmed or sweep_confirmed or price_at_poi
        
        confluences = []
        if choch_confirmed: confluences.append("LTF CHoCH")
        if sweep_confirmed: confluences.append("LTF Sweep")
        if price_at_poi: confluences.append(f"LTF POI Tap ({poi_type})")
        
        # Inject OTE variables into indicators for AI payload
        h4_ote_active = False
        if direction == "BULLISH":
            h4_ote_active = fib_0786 <= current_price <= fib_07
        else:
            h4_ote_active = fib_07 <= current_price <= fib_0786
            
        indicators["h4_ote_active"] = h4_ote_active
        indicators["h4_ote_direction"] = direction
        indicators["h4_fib_levels"] = {
            "direction": direction,
            "low": round(low, 2),
            "high": round(high, 2),
            "0.70_level": round(fib_07, 2),
            "0.786_level": round(fib_0786, 2)
        }
        
        decision = "HOLD"
        trade_details = {}
        reason = ""
        
        if direction == "BULLISH":
            # Invalidated setup if support is broken (price below swing low)
            if current_price < low:
                return {
                    "decision": "HOLD",
                    "smc_score": 0,
                    "reasoning_summary": f"H4 Bullish structure invalidated: price ({current_price:.2f}) broke below swing low support ({low:.2f})."
                }

            # Entry 1 (0.7 level)
            if not self.traded_swings[swing_id]["entry_1"] and len(bot_buys) == 0:
                if fib_0786 < current_price <= fib_07:
                    if not has_confirmation:
                        return {
                            "decision": "HOLD",
                            "smc_score": 50,
                            "reasoning_summary": f"H4 Bullish pullback in 0.7 zone ({current_price:.2f} <= {fib_07:.2f}). Awaiting M1/M5 CHoCH/sweep/POI."
                        }
                    decision = "BUY"
                    entry_price = current_price
                    sl = min(low - 0.5, fib_0786 - 1.0)
                    min_rr = getattr(config, "MIN_RR_RATIO", 2.0)
                    tp = entry_price + abs(entry_price - sl) * min_rr
                    
                    trade_details = {
                        "order_type": "MARKET",
                        "entry": round(entry_price, 2),
                        "sl": round(sl, 2),
                        "tp1": round(tp, 2)
                    }
                    reason = f"Bullish 4H Fib setup. Price at 0.7 level ({fib_07:.2f}) with LTF confluences: {', '.join(confluences)}. Triggering Entry 1."
                    self.traded_swings[swing_id]["entry_1"] = True
                    
            # Entry 2 (0.786 level)
            elif not self.traded_swings[swing_id]["entry_2"] and len(bot_buys) <= 1:
                if low <= current_price <= fib_0786:
                    if not has_confirmation:
                        return {
                            "decision": "HOLD",
                            "smc_score": 50,
                            "reasoning_summary": f"H4 Bullish pullback in 0.786 zone ({current_price:.2f} <= {fib_0786:.2f}). Awaiting M1/M5 CHoCH/sweep/POI."
                        }
                    decision = "BUY"
                    entry_price = current_price
                    sl = min(low - 0.5, fib_0786 - 1.0)
                    min_rr = getattr(config, "MIN_RR_RATIO", 2.0)
                    tp = entry_price + abs(entry_price - sl) * min_rr
                    
                    trade_details = {
                        "order_type": "MARKET",
                        "entry": round(entry_price, 2),
                        "sl": round(sl, 2),
                        "tp1": round(tp, 2)
                    }
                    reason = f"Bullish 4H Fib setup. Price at 0.786 level ({fib_0786:.2f}) with LTF confluences: {', '.join(confluences)}. Triggering Entry 2."
                    self.traded_swings[swing_id]["entry_2"] = True
                    self.traded_swings[swing_id]["entry_1"] = True
                    
        elif direction == "BEARISH":
            # Invalidated setup if resistance is broken (price above swing high)
            if current_price > high:
                return {
                    "decision": "HOLD",
                    "smc_score": 0,
                    "reasoning_summary": f"H4 Bearish structure invalidated: price ({current_price:.2f}) broke above swing high resistance ({high:.2f})."
                }

            # Entry 1 (0.7 level)
            if not self.traded_swings[swing_id]["entry_1"] and len(bot_sells) == 0:
                if fib_07 <= current_price < fib_0786:
                    if not has_confirmation:
                        return {
                            "decision": "HOLD",
                            "smc_score": 50,
                            "reasoning_summary": f"H4 Bearish pullback in 0.7 zone ({current_price:.2f} >= {fib_07:.2f}). Awaiting M1/M5 CHoCH/sweep/POI."
                        }
                    decision = "SELL"
                    entry_price = current_price
                    sl = max(high + 0.5, fib_0786 + 1.0)
                    min_rr = getattr(config, "MIN_RR_RATIO", 2.0)
                    tp = entry_price - abs(entry_price - sl) * min_rr
                    
                    trade_details = {
                        "order_type": "MARKET",
                        "entry": round(entry_price, 2),
                        "sl": round(sl, 2),
                        "tp1": round(tp, 2)
                    }
                    reason = f"Bearish 4H Fib setup. Price at 0.7 level ({fib_07:.2f}) with LTF confluences: {', '.join(confluences)}. Triggering Entry 1."
                    self.traded_swings[swing_id]["entry_1"] = True
                    
            # Entry 2 (0.786 level)
            elif not self.traded_swings[swing_id]["entry_2"] and len(bot_sells) <= 1:
                if fib_0786 <= current_price <= high:
                    if not has_confirmation:
                        return {
                            "decision": "HOLD",
                            "smc_score": 50,
                            "reasoning_summary": f"H4 Bearish pullback in 0.786 zone ({current_price:.2f} >= {fib_0786:.2f}). Awaiting M1/M5 CHoCH/sweep/POI."
                        }
                    decision = "SELL"
                    entry_price = current_price
                    sl = max(high + 0.5, fib_0786 + 1.0)
                    min_rr = getattr(config, "MIN_RR_RATIO", 2.0)
                    tp = entry_price - abs(entry_price - sl) * min_rr
                    
                    trade_details = {
                        "order_type": "MARKET",
                        "entry": round(entry_price, 2),
                        "sl": round(sl, 2),
                        "tp1": round(tp, 2)
                    }
                    reason = f"Bearish 4H Fib setup. Price at 0.786 level ({fib_0786:.2f}) with LTF confluences: {', '.join(confluences)}. Triggering Entry 2."
                    self.traded_swings[swing_id]["entry_2"] = True
                    self.traded_swings[swing_id]["entry_1"] = True
                    
        return {
            "decision": decision,
            "smc_score": 100 if decision != "HOLD" else 0,
            "trade_details": trade_details,
            "reasoning_summary": reason if reason else f"H4 {direction} swing active (Low: {low:.2f}, High: {high:.2f}). Price {current_price:.2f} outside entry zones or already traded."
        }
