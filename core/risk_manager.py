import config

class RiskManager:
    def __init__(self, mt5_connector=None):
        self.mt5 = mt5_connector
        self._cached_funded_amount = 0.0

    def calculate_position_size(self, balance, risk_percent, entry, sl, symbol_info, confidence_score=0) -> float:
        """Calculates lot size based on 0.01 lots per $1000 of account balance."""
        try:
            lots = (balance / 1000.0) * 0.01
            lots = round(lots, 2)
            lots = max(0.01, lots)
            
            min_lot = getattr(symbol_info, 'volume_min', 0.01) if symbol_info else 0.01
            max_lot = getattr(symbol_info, 'volume_max', 50.0) if symbol_info else 50.0
            lot_step = getattr(symbol_info, 'volume_step', 0.01) if symbol_info else 0.01
            
            lots = round(round(lots / lot_step) * lot_step, 2)
            lots = min(max_lot, max(min_lot, lots))
            return round(lots, 2)
        except Exception as e:
            from utils.logger import log_error
            log_error(f"Error calculating position size: {e}")
            return 0.01


    def _get_current_drawdown_percent(self, current_equity) -> float:
        funded = getattr(config, "FUNDED_AMOUNT", 1000.0)
        if funded <= 0: 
            # If funded is 0, we can't calculate drawdown easily without a reference
            return 0.0
        return max(0.0, (funded - current_equity) / funded)

    def get_funded_amount(self, account_info) -> float:
        """Auto-detects funded amount from balance if config.FUNDED_AMOUNT is 0."""
        funded = getattr(config, "FUNDED_AMOUNT", 0.0)
        if funded <= 0:
            if self._cached_funded_amount > 0:
                return self._cached_funded_amount
                
            if self.mt5:
                try:
                    initial = self.mt5.get_initial_balance()
                    if initial > 0:
                        # Add a tiny buffer (1%) to the initial balance to prevent instant drawdown breach from spread
                        self._cached_funded_amount = initial * 1.01
                        return self._cached_funded_amount
                except: pass
                
            # Auto-detect from current balance as fallback
            balance = account_info.get("balance", 1000.0)
            # Round to nearest 100 and add a small buffer for stability
            funded = round(balance / 100) * 100
            if funded <= 0: funded = balance
            
            # If we are auto-detecting from a live balance, add 1% buffer 
            # so the first trade's spread doesn't trigger a drawdown breach
            self._cached_funded_amount = float(funded) * 1.01
        return float(self._cached_funded_amount)

    def check_daily_loss_limit(self, account_info, todays_trades) -> bool:
        """Daily loss limit check based on starting daily equity."""
        closed_trades = [t for t in todays_trades if t.get('direction') == "CLOSE"]
        closed_profit = sum(t.get('profit', 0) for t in closed_trades)
        
        balance = account_info.get("balance", 0)
        floating_profit = account_info.get("profit", 0)
        
        # Start of day equity
        start_of_day_equity = balance - closed_profit
        if start_of_day_equity <= 0:
            return False
            
        total_pnl_today = closed_profit + floating_profit
        
        # Absolute daily drawdown limit check (e.g., -$80 USD)
        max_loss_usd = getattr(config, "MAX_DAILY_LOSS_USD", 80.0)
        if total_pnl_today <= -max_loss_usd:
            return True
            
        if total_pnl_today < 0:
            loss_percent = (-total_pnl_today / start_of_day_equity) * 100
            # config value is in percent (e.g., 0.5)
            if loss_percent >= getattr(config, "DAILY_LOSS_LIMIT_PERCENT", 0.5):
                return True
        return False

    def check_overall_loss_limit(self, account_info) -> bool:
        """Overall drawdown limit check from initial funded amount."""
        funded = self.get_funded_amount(account_info)
        equity = account_info.get("equity", 0)
        
        if funded <= 0:
            return False
            
        drawdown_percent = ((funded - equity) / funded) * 100
        # config value is in percent (e.g., 5.0)
        if drawdown_percent >= getattr(config, "OVERALL_LOSS_LIMIT_PERCENT", 5.0):
            return True
        return False

    def check_floating_loss_limit(self, account_info) -> bool:
        """Checks if current floating loss exceeds the limit."""
        funded = self.get_funded_amount(account_info)
        floating_profit = account_info.get("profit", 0)
        
        if funded <= 0 or floating_profit >= 0:
            return False
            
        floating_loss_percent = (-floating_profit / funded) * 100
        if floating_loss_percent >= getattr(config, "FLOATING_LOSS_LIMIT_PERCENT", 0.5):
            return True
        return False

    def check_daily_profit_target(self, todays_trades, account_info) -> bool:
        """Daily profit target check based on funded amount."""
        funded = self.get_funded_amount(account_info)
        closed_trades = [t for t in todays_trades if t.get('direction') == "CLOSE"]
        closed_profit = sum(t.get('profit', 0) for t in closed_trades)
        
        # config value is in percent (e.g., 5.0)
        target_amount = funded * (getattr(config, "DAILY_PROFIT_TARGET_PERCENT", 5.0) / 100)
        return closed_profit >= target_amount

    def get_focus_mode(self, account_info) -> str:
        """Returns RECOVERY if account equity is in a drawdown, else NORMAL."""
        funded = self.get_funded_amount(account_info)
        equity = account_info.get("equity", 0)
        return "RECOVERY" if equity < funded else "NORMAL"

    def check_circuit_breaker(self, todays_trades) -> bool:
        if len(todays_trades) < getattr(config, "MAX_CONSECUTIVE_LOSSES", 5):
            return False
            
        # Filter for closed trades only (trades with profit)
        closed_trades = [t for t in todays_trades if t.get('direction') == "CLOSE"]
        
        if len(closed_trades) < getattr(config, "MAX_CONSECUTIVE_LOSSES", 5):
            return False

        # Check last N trades
        losses = 0
        for trade in sorted(closed_trades, key=lambda x: x['time'], reverse=True):
            if trade['profit'] < 0:
                losses += 1
                if losses >= getattr(config, "MAX_CONSECUTIVE_LOSSES", 5):
                    return True
            else:
                break # Streak broken
        return False

    def check_daily_limit(self, todays_trades) -> bool:
        return len(todays_trades) >= getattr(config, "MAX_TRADES_PER_DAY", 1000)

    def _get_equity_peaks(self, current_equity) -> tuple:
        import os
        import json
        from datetime import date
        
        peaks_file = os.path.join(config.DATA_DIR, "equity_peaks.json")
        today_str = str(date.today())
        
        # Default peaks
        daily_peak = current_equity
        overall_peak = current_equity
        
        if os.path.exists(peaks_file):
            try:
                with open(peaks_file, "r") as f:
                    data = json.load(f)
                overall_peak = max(data.get("overall_peak_equity", current_equity), current_equity)
                
                # Check if it is a new day
                if data.get("last_updated_date") == today_str:
                    daily_peak = max(data.get("daily_peak_equity", current_equity), current_equity)
                else:
                    daily_peak = current_equity
            except Exception:
                pass
                
        # Save updated peaks
        try:
            with open(peaks_file, "w") as f:
                json.dump({
                    "daily_peak_equity": daily_peak,
                    "overall_peak_equity": overall_peak,
                    "last_updated_date": today_str
                }, f, indent=4)
        except Exception:
            pass
            
        return daily_peak, overall_peak

    def get_compliance_report(self, account_info, todays_trades) -> dict:
        """Generates a detailed compliance report with max-equity-based trailing drawdowns."""
        funded = self.get_funded_amount(account_info)
        equity = account_info.get("equity", 0.0)
        
        # Get/update peak equity trackers
        daily_peak, overall_peak = self._get_equity_peaks(equity)
        
        # Daily trailing drawdown limit (3%)
        daily_loss_limit_pct = getattr(config, "DAILY_LOSS_LIMIT_PERCENT", 3.0)
        daily_loss_limit_usd = daily_peak * daily_loss_limit_pct / 100.0
        current_daily_pnl = equity - daily_peak
        dist_to_daily_breach = daily_loss_limit_usd + current_daily_pnl
        
        # Overall trailing drawdown limit (4%)
        overall_loss_limit_pct = getattr(config, "OVERALL_LOSS_LIMIT_PERCENT", 4.0)
        overall_loss_limit_usd = overall_peak * overall_loss_limit_pct / 100.0
        current_overall_drawdown = overall_peak - equity
        dist_to_overall_breach = overall_loss_limit_usd - current_overall_drawdown
        
        # Profit Target Tracking (10% of capital)
        profit_target_pct = getattr(config, "DAILY_PROFIT_TARGET_PERCENT", 10.0)
        profit_target_usd = funded * profit_target_pct / 100.0
        
        closed_trades = [t for t in todays_trades if t.get('direction') == "CLOSE"]
        closed_profit = sum(t.get('profit', 0) for t in closed_trades)
        target_remaining = max(0.0, profit_target_usd - closed_profit)
        
        return {
            "initial_funded_amount": funded,
            "starting_daily_equity": round(daily_peak, 2),
            "current_equity": round(equity, 2),
            "rules": {
                "max_daily_loss_usd": round(daily_loss_limit_usd, 2),
                "max_overall_drawdown_usd": round(overall_loss_limit_usd, 2),
                "profit_target_usd": round(profit_target_usd, 2)
            },
            "status": {
                "daily_pnl_usd": round(current_daily_pnl, 2),
                "overall_drawdown_usd": round(current_overall_drawdown, 2),
                "distance_to_daily_breach": round(dist_to_daily_breach, 2),
                "distance_to_overall_breach": round(dist_to_overall_breach, 2),
                "profit_target_remaining": round(target_remaining, 2)
            },
            "is_breached": dist_to_daily_breach <= 0.0 or dist_to_overall_breach <= 0.0
        }


    def calculate_sl_price_adaptive(self, direction, entry, atr, structure_low_or_high, multiplier) -> float:
        """Calculates SL based on adaptive ATR multiplier and structural invalidation."""
        max_sl_points = getattr(config, "MAX_SL_POINTS_XAUUSD", 5.0)
        
        if direction == "BUY":
            sl_atr = entry - (multiplier * atr)
            sl = min(sl_atr, structure_low_or_high) if structure_low_or_high > 0 else sl_atr
            if (entry - sl) > max_sl_points: sl = entry - max_sl_points
            if sl % 1 == 0: sl -= 0.3
            return round(sl, 2)
        else:
            sl_atr = entry + (multiplier * atr)
            sl = max(sl_atr, structure_low_or_high) if structure_low_or_high > 0 else sl_atr
            if (sl - entry) > max_sl_points: sl = entry + max_sl_points
            if sl % 1 == 0: sl += 0.3
            return round(sl, 2)

    def calculate_sl_price(self, direction, entry, atr, structure_low_or_high) -> float:
        """Calculates SL based on 1.5x ATR and structural invalidation."""
        # Use new config-based multipliers for strict strategy adherence
        sl_multiplier = getattr(config, "ATR_SL_MULTIPLIER", 1.5)
        max_sl_points = getattr(config, "MAX_SL_POINTS_XAUUSD", 5.0)
        
        if direction == "BUY":
            sl_atr = entry - (sl_multiplier * atr)
            # Compare with provided structure level if any
            sl = min(sl_atr, structure_low_or_high) if structure_low_or_high > 0 else sl_atr
            
            # Enforce max SL constraint
            if (entry - sl) > max_sl_points:
                sl = entry - max_sl_points
            
            # Avoid round numbers for stop hunts
            if sl % 1 == 0: sl -= 0.3
            return round(sl, 2)
        else:
            sl_atr = entry + (sl_multiplier * atr)
            sl = max(sl_atr, structure_low_or_high) if structure_low_or_high > 0 else sl_atr
            
            # Enforce max SL constraint
            if (sl - entry) > max_sl_points:
                sl = entry + max_sl_points
                
            if sl % 1 == 0: sl += 0.3
            return round(sl, 2)

    def validate_rr_ratio(self, entry, sl, tp) -> float:
        """Calculates the Reward-to-Risk ratio."""
        try:
            risk = abs(entry - sl)
            reward = abs(tp - entry)
            if risk == 0:
                return 0.0
            return round(reward / risk, 2)
        except:
            return 0.0
