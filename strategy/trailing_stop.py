from utils.logger import log_info, log_warning
import config

class TrailingStopManager:
    def __init__(self, mt5_connector):
        self.mt5 = mt5_connector

    def update_trailing_stop(self, pos, current_tick) -> bool:
        """
        Implements MT5-style trailing stop: 
        Moves SL behind the price at a fixed distance once profit reaches a threshold.
        """
        ticket = pos["ticket"]
        direction = pos["direction"]
        current_sl = pos["sl"]
        entry = pos["entry"]
        symbol = pos["symbol"]
        
        # Get current price based on direction
        bid = current_tick["bid"]
        ask = current_tick["ask"]
        price = bid if direction == "BUY" else ask

        # Calculate profit in points
        # 1.0 point in Gold (XAUUSD) = 1.00 USD price change
        if direction == "BUY":
            profit_points = price - entry
        else:
            profit_points = entry - price

        # Trailing stop parameters from config
        trail_points = getattr(config, "TRAILING_STOP_POINTS", 5.0)
        trail_step = getattr(config, "TRAILING_STOP_STEP", 0.5)
        be_offset = getattr(config, "BREAKEVEN_OFFSET_POINTS", 0.2)

        # 1. Check if we have reached the minimum profit to start trailing
        if profit_points < trail_points:
            return False

        # 2. Calculate the target SL level (fixed distance behind current price)
        # Ensure target_sl is at least at (entry + be_offset) to lock in small profit
        if direction == "BUY":
            target_sl = price - trail_points
            min_profit_sl = entry + be_offset
            target_sl = max(target_sl, min_profit_sl)
            
            # Only move SL up
            if target_sl > current_sl + trail_step:
                if self.mt5.modify_sl(ticket, round(target_sl, 2)):
                    log_info(f"📈 Trailing Stop: BUY {ticket} SL moved to {target_sl:.2f} (Profit: {profit_points:.2f} pts)")
                    return True
        else: # SELL
            target_sl = price + trail_points
            min_profit_sl = entry - be_offset
            target_sl = min(target_sl, min_profit_sl)
            
            # Only move SL down (and handle current_sl=0 if it wasn't set)
            if current_sl == 0 or target_sl < current_sl - trail_step:
                if self.mt5.modify_sl(ticket, round(target_sl, 2)):
                    log_info(f"📉 Trailing Stop: SELL {ticket} SL moved to {target_sl:.2f} (Profit: {profit_points:.2f} pts)")
                    return True

        return False
