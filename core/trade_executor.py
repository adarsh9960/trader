import json
from datetime import datetime
import os
import time
import MetaTrader5 as mt5
from core.risk_manager import RiskManager
from strategy.trailing_stop import TrailingStopManager
import config
from utils.logger import log_info, log_error, log_trade, log_warning, log_success

class TradeExecutor:
    def __init__(self, mt5_connector, telegram_alerter):
        self.mt5 = mt5_connector
        self.telegram = telegram_alerter
        self.risk_manager = RiskManager()
        self.trailing_stop = TrailingStopManager(self.mt5)
        self.trade_log_file = os.path.join(config.DATA_DIR, "trade_log.json")
        self.daily_stats_file = os.path.join(config.DATA_DIR, "daily_stats.json")
        self.sent_updates = set() # Track tickets that already got their 120s update

        # Ensure data dir exists
        if not os.path.exists(config.DATA_DIR):
            os.makedirs(config.DATA_DIR)
        if not os.path.exists(self.trade_log_file):
            with open(self.trade_log_file, "w") as f: json.dump([], f)
        if not os.path.exists(self.daily_stats_file):
            with open(self.daily_stats_file, "w") as f: json.dump({}, f)

    def execute_trade(self, claude_decision, account_info, atr, symbol=None, indicators=None,
                      force_news_trade: bool = False) -> dict:
        if symbol is None:
            symbol = config.MT5_SYMBOL

        td = claude_decision.get("trade_details", {}) if claude_decision else {}
        is_news = bool(
            force_news_trade
            or claude_decision.get("is_news_trade", False)
            or td.get("is_news_trade", False)
        )
        
        # Enforce no trades in Asian session — except dedicated red-folder news entries
        from core.session_manager import SessionManager
        session_mgr = SessionManager()
        if session_mgr.get_current_session() == "ASIAN" and not is_news:
            log_warning(f"Blocking trade execution on {symbol}: Asian session active.")
            return {"success": False, "error": "Asian session active (Trading blocked)"}

        indicators = indicators or {}
        direction = claude_decision.get("decision")
        
        # Get execution type from AI decision (default to MARKET for precision)
        exec_type = td.get("order_type", "MARKET").upper()
        if exec_type not in ["MARKET", "LIMIT"]:
            exec_type = "MARKET"
            
        tick = self.mt5.get_current_price(symbol)
        if not tick: return {"success": False, "error": "Could not fetch current price"}
        
        # Determine the price to use for risk calculation
        # For MARKET: use current tick. For LIMIT: use AI's entry price.
        current_market_price = tick["ask"] if direction == "BUY" else tick["bid"]
        entry_price = float(td.get("entry", current_market_price)) if exec_type == "LIMIT" else current_market_price
        
        # Normalize SL/TP to real price to avoid AI hallucination errors
        ai_sl = td.get("sl", 0)
        ai_tp = td.get("tp1", 0)
        
        # ── VOLATILITY ADAPTIVE SIZING ──
        regime = indicators.get("volatility_regime", "TRENDING")
        sl_mult = getattr(config, "ATR_SL_MULTIPLIER", 1.5)
        tp_mult = getattr(config, "ATR_TP_MULTIPLIER", 3.0)
        
        if regime == "EXPLOSIVE":
            # Widen stops and targets for big moves
            sl_mult *= 1.2
            tp_mult *= 1.5
            log_info(f"Regime: EXPLOSIVE. Adaptive Multipliers: SL x{sl_mult:.1f}, TP x{tp_mult:.1f}")
        elif regime == "RANGE_SCALP":
            # Tighten everything for small ranges
            sl_mult *= 0.8
            tp_mult = sl_mult * 2.0 # Force 1:2 in tight ranges
            log_info(f"Regime: RANGE_SCALP. Adaptive Multipliers: SL x{sl_mult:.1f}, TP x{tp_mult:.1f}")

        # ── SL/TP CALCULATION ──
        if is_news and ai_sl and ai_tp:
            # Honour dedicated news-trade SL/TP (wider stops, expected news move)
            sl = float(ai_sl)
            tp1 = float(ai_tp)
            # Sanity: SL must be on correct side of entry
            if direction == "BUY" and sl >= entry_price:
                sl = entry_price - max(atr * getattr(config, "NEWS_TRADE_SL_ATR_MULT", 1.8), 2.0)
            if direction == "SELL" and sl <= entry_price:
                sl = entry_price + max(atr * getattr(config, "NEWS_TRADE_SL_ATR_MULT", 1.8), 2.0)
            if direction == "BUY" and tp1 <= entry_price:
                tp1 = entry_price + abs(entry_price - sl) * getattr(config, "NEWS_TRADE_RR", 2.0)
            if direction == "SELL" and tp1 >= entry_price:
                tp1 = entry_price - abs(entry_price - sl) * getattr(config, "NEWS_TRADE_RR", 2.0)
        else:
            # 1. Calculate Stop Loss first, as it may be widened by structure
            sl = self.risk_manager.calculate_sl_price_adaptive(direction, entry_price, atr, ai_sl, sl_mult)

            # 2. Calculate the distance in price from entry to the final SL
            sl_distance_points = abs(entry_price - sl)

            # 3. Calculate the TP distance by multiplying the SL distance by the RR ratio
            # This FORCES the TP to respect the configured RR, regardless of how wide the SL is.
            min_rr = getattr(config, "MIN_RR_RATIO", 1.5)
            tp_distance_points = sl_distance_points * min_rr

            # 4. Calculate the final TP price
            if direction == "BUY":
                tp1 = entry_price + tp_distance_points
            else:  # SELL
                tp1 = entry_price - tp_distance_points

        # Dynamic lot sizing based on equity and risk distance
        symbol_info = self.mt5.get_symbol_info(symbol)
        if not symbol_info:
             return {"success": False, "error": f"Could not fetch symbol info for {symbol}"}

        # Scale down risk for news/geopolitical trades
        risk_pct = config.RISK_PER_TRADE_PERCENT
        if is_news:
            news_risk_mult = getattr(config, "NEWS_TRADE_RISK_MULTIPLIER", 0.2)
            risk_pct = max(0.1, risk_pct * news_risk_mult)
            log_info(
                f"📰 News Trade detected. Scaling risk down from "
                f"{config.RISK_PER_TRADE_PERCENT}% to {risk_pct}% (multiplier {news_risk_mult})"
            )

        lots = self.risk_manager.calculate_position_size(
            account_info.get("balance", 1000.0),
            risk_pct,
            entry_price,
            sl,
            symbol_info,
            claude_decision.get("confidence", {}).get("score", 0)
        )

        focus_mode = self.risk_manager.get_focus_mode(account_info)
        if claude_decision.get("is_skill_trade") or td.get("is_skill_trade"):
            sk = claude_decision.get("skill") or td.get("skill") or "skill"
            comment = f"AURUM {str(sk)[:12]} {direction}"[:31]
        elif is_news:
            comment = f"AURUM NEWS {direction}"
        elif focus_mode == "RECOVERY":
            # Scale down lot size by 50% for safety (but not below 0.01)
            lots = max(0.01, round(lots * 0.5, 2))
            comment = f"AURUM {direction} {exec_type} REC .x"
            log_info(f"Account in RECOVERY mode. Lot size reduced to {lots}")
        else:
            comment = f"AURUM {direction} {exec_type} SCALP .x"
        
        # Check Max Open Positions (Only counting bot trades)
        open_positions = self.mt5.get_open_positions(symbol, only_bot_trades=True)
        
        # Counter-trade logic: Close opposite positions before executing new trade
        opposite_direction = "SELL" if direction == "BUY" else "BUY"
        opposite_positions = [p for p in open_positions if p["direction"] == opposite_direction]
        if opposite_positions:
            log_info(f"🔄 Counter Trade: Closing {len(opposite_positions)} opposite {opposite_direction} position(s) before opening {direction}...")
            for pos in opposite_positions:
                if self.mt5.close_position(pos['ticket']):
                    self._notify_closed_trade(pos['ticket'], pos['profit'], pos['lots'], f"Counter trade: {direction} signal")
            # Refresh open positions after closing
            open_positions = self.mt5.get_open_positions(symbol, only_bot_trades=True)

        max_pos = getattr(config, "MAX_OPEN_POSITIONS", 3)
        
        if len(open_positions) >= max_pos and not is_news:
             log_warning(f"Max bot positions reached ({len(open_positions)}). Limit: {max_pos}. Skipping trade.")
             return {"success": False, "error": f"Max bot positions reached ({max_pos})"}

        # Check for same direction trades to prevent stacking too many in one move
        # Red-folder news trades are allowed even if a same-dir scalp is open.
        same_dir_trades = [p for p in open_positions if p["direction"] == direction]
        max_same_dir = 2 if getattr(config, "ACTIVE_STRATEGY", "GOLD_AI") == "GOLD_FIBONACCI" else 1
        if len(same_dir_trades) >= max_same_dir and not is_news:
             log_info(f"Already have {len(same_dir_trades)} {direction} trade(s) open for {symbol}. Skipping stack.")
             return {"success": False, "error": f"Existing {direction} trade limit reached"}

        log_info(f"Placing {direction} {exec_type} {lots} lots on {symbol} at {entry_price} (SL: {sl}, TP: {tp1})...")
        
        if exec_type == "LIMIT":
            result = self.mt5.place_limit_order(symbol, direction, lots, entry_price, sl, tp1, comment)
        else:
            result = self.mt5.place_market_order(symbol, direction, lots, sl, tp1, comment)
        
        if result["success"]:
            trade_data = {
                "ticket": result["ticket"],
                "time": datetime.now().isoformat(),
                "symbol": symbol,
                "direction": direction,
                "type": exec_type,
                "lots": lots,
                "entry": result["entry_price"] if result["entry_price"] else entry_price,
                "sl": sl,
                "tp1": tp1,
                "status": "OPEN",
                "tp1_hit": False,
                "is_news_trade": is_news,
                "news_event": claude_decision.get("news_event") or td.get("news_event"),
            }
            self._save_trade_to_db(trade_data)
            result["lots"] = lots
            # News manager sends its own open alert — avoid duplicate spam
            if not is_news:
                self.telegram.send_trade_alert(claude_decision, lots, trade_data["entry"], sl, tp1, tp1)
        else:
            error_msg = str(result.get("error"))
            log_error(f"Trade execution failed on {symbol}: {error_msg}")
            self.telegram.send_error_alert(f"Trade failed on {symbol}: <b>{error_msg}</b>")
                
        return result


    def manage_open_trades(self, open_positions) -> None:
        if not open_positions: return
        
        # Load account info for profit calculation
        acc = self.mt5.get_account_info()
        if not acc: return
        
        account_size = acc.get("balance", config.FUNDED_AMOUNT)
        # Max profit target (0.07% of account size)
        max_profit_usd = account_size * (config.DAILY_PROFIT_TARGET_PERCENT / 100)
        
        for pos in open_positions:
            ticket = pos["ticket"]
            profit = pos["profit"]
            entry = pos["entry"]
            direction = pos["direction"]
            symbol = pos["symbol"]
            current_sl = pos.get("sl", 0)
            pips = pos.get("pips", 0) # Points profit
            
            # Fetch current tick for price, trailing stop AND time sync
            tick = self.mt5.get_current_price(symbol)
            if not tick: continue # Skip if we can't get current data

            # ── TIMING & HOLDING LOGIC ──
            # Use market server time (tick['time']) for precise duration check
            # This prevents premature moves due to local clock offsets
            market_time = tick.get("time", time.time())
            open_time_ts = pos["time"]
            duration_seconds = market_time - open_time_ts

            # ── SL MODIFICATION & EXIT DELAY ──
            # User requested: Do not close or modify trade within minimum hold time
            wait_time = getattr(config, "MIN_HOLD_TIME_SECONDS", 120)
            if duration_seconds < wait_time:
                continue

            # 1. ── AUTOMATIC CLOSE AT MAX PROFIT ──
            if profit >= max_profit_usd:
                log_info(f"Target reached (${profit:,.2f} >= ${max_profit_usd:,.2f}). Closing ticket {ticket}...")
                if self.mt5.close_position(ticket):
                    self._notify_closed_trade(ticket, profit, pos["lots"], "Daily Target Reached")
                    continue
            
            # Send one-time notification that trade is now in management phase
            if ticket not in self.sent_updates:
                self.telegram.send_position_update(pos, int(duration_seconds))
                self.sent_updates.add(ticket)

            # 2. ── TRAILING STOP (MT5 STYLE) ──
            self.trailing_stop.update_trailing_stop(pos, tick)

            # 3. ── DYNAMIC BREAK-EVEN (POINT BASED) ──
            # Move to BE as soon as price hits BE_TRIGGER_POINTS, regardless of time
            be_trigger = getattr(config, "BE_TRIGGER_POINTS", 2.0)
            be_offset = getattr(config, "BREAKEVEN_OFFSET_POINTS", 0.2)
            
            if pips >= be_trigger:
                new_sl = entry + be_offset if direction == "BUY" else entry - be_offset
                
                # Check if moving SL would be an improvement
                is_improvement = False
                if direction == "BUY":
                    is_improvement = new_sl > current_sl
                else: # SELL
                    is_improvement = new_sl < current_sl if current_sl > 0 else True
                
                if is_improvement:
                    if self.mt5.modify_sl(ticket, round(new_sl, 2)):
                        log_info(f"⚡ BE Trigger: Moved SL to BE + {be_offset} for ticket {ticket} ({pips:.1f} points profit)")

            # 4. ── LOW PROFIT EXIT (After Hold Time) ──
            if getattr(config, "LOW_PROFIT_EXIT_SECONDS", 0) > 0 and profit > 0 and duration_seconds > config.LOW_PROFIT_EXIT_SECONDS:
                log_info(f"Low profit exit triggered after {duration_seconds}s. Profit: ${profit}")
                if self.mt5.close_position(ticket):
                    self._notify_closed_trade(ticket, profit, pos["lots"], "Low Profit Exit")
                    continue

    def _notify_closed_trade(self, ticket, profit, lots, reason):
        # Fetch final close price
        time.sleep(0.5)
        history = mt5.history_deals_get(ticket=ticket)
        close_price = "Unknown"
        if history:
            close_price = history[-1].price

        if profit < 0:
            self.telegram._send_message(
                f"🚨 <b>EMERGENCY: DATA CENTER CRASHING</b>\n"
                f"🆔 Ticket: <code>{ticket}</code>\n"
                f"❌ Loss Incurred: <b>${profit:,.2f}</b>\n"
                f"⚠️ <i>Warning: Data center health at 0%. Processor death sequence initiated.</i>"
            )
        else:
            self.telegram._send_message(
                f"✅ <b>TRADE CLOSED ({reason})</b>\n"
                f"🆔 Ticket: <code>{ticket}</code>\n"
                f"📊 Lot Size: <b>{lots}</b>\n"
                f"💰 Net Profit: <b>${profit:,.2f}</b>\n"
                f"🏁 Exit Price: <b>{close_price}</b>\n"
                f"🎯 Strategy: Volatile 1-5 USD Scalp"
            )

    def _save_trade_to_db(self, trade_data):
        try:
            with open(self.trade_log_file, "r") as f:
                trade_db = json.load(f)
        except (json.JSONDecodeError, FileNotFoundError):
            trade_db = []
            
        trade_db.append(trade_data)
        self._save_db(trade_db)

    def _save_db(self, trade_db):
        with open(self.trade_log_file, "w") as f:
            json.dump(trade_db, f, indent=4)

    def close_all_positions(self, symbol, reason="Manual") -> None:
        log_warning(f"Closing all positions for {symbol} due to: {reason}")
        open_positions = self.mt5.get_open_positions(symbol, only_bot_trades=False)
        if not open_positions:
            log_info(f"No open positions found for {symbol} to close.")
            return

        for pos in open_positions:
            ticket = pos["ticket"]
            profit = pos["profit"]
            lots = pos["lots"]
            if self.mt5.close_position(ticket):
                log_success(f"Successfully closed ticket {ticket} ({reason})")
                self._notify_closed_trade(ticket, profit, lots, reason)
            else:
                log_error(f"Failed to close ticket {ticket} for {symbol}")
