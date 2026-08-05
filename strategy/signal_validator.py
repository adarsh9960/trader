import config
from utils.logger import log_warning

class SignalValidator:
    def __init__(self, risk_manager):
        self.risk_manager = risk_manager
        self.last_rejection_reason = ""

    def validate(self, decision: dict, current_tick: dict, indicators: dict) -> bool:
        self.last_rejection_reason = ""
        action = decision.get("decision")
        
        if action not in ["BUY", "SELL"]:
            self.last_rejection_reason = "Decision is not BUY or SELL"
            return False
            
        conf = decision.get("confidence", {}).get("score")
        if conf is None:
            conf = decision.get("smc_score", 100)
            
        if conf < config.MIN_CONFIDENCE_TO_TRADE:
            reason = f"Confidence {conf}% is below minimum required {config.MIN_CONFIDENCE_TO_TRADE}%"
            log_warning(reason)
            self.last_rejection_reason = reason
            return False
            
        # ── 1. HARD TREND FILTER (Relaxed for Reversal & Pullback Scalping) ──
        h4_trend = indicators.get("ema_trend_h4", "NEUTRAL")
        h1_trend = indicators.get("ema_trend_h1", "NEUTRAL")
        m5_choch = indicators.get("smc_m5", {}).get("choch", False)
        m1_choch = indicators.get("smc_m1", {}).get("choch", False)
        
        # We allow trades against the trend if:
        # 1. Confidence is very high (>= 75)
        # 2. A CHoCH (Change of Character) is detected on M5 or M1
        # 3. H4 OTE pullback is active
        # 4. We are running the Gold Fibonacci strategy (swing pullback model)
        is_reversal_setup = (
            m5_choch or 
            m1_choch or 
            conf >= 75 or 
            indicators.get("h4_ote_active", False) or
            getattr(config, "ACTIVE_STRATEGY", "GOLD_AI") == "GOLD_FIBONACCI"
        )
        
        if not is_reversal_setup:
            if action == "BUY":
                if h4_trend == "BEARISH" and h1_trend == "BEARISH":
                    reason = f"Trend Filter: BUY rejected. H4/H1 are BEARISH and no reversal detected."
                    log_warning(reason)
                    self.last_rejection_reason = reason
                    return False
            elif action == "SELL":
                if h4_trend == "BULLISH" and h1_trend == "BULLISH":
                    reason = f"Trend Filter: SELL rejected. H4/H1 are BULLISH and no reversal detected."
                    log_warning(reason)
                    self.last_rejection_reason = reason
                    return False

        # ── 3. RISK-REWARD VALIDATION ──
        td = decision.get("trade_details")
        if not td:
            self.last_rejection_reason = "Missing trade details"
            return False
        
        entry = td.get("entry")
        sl = td.get("sl")
        tp1 = td.get("tp1", 0)
        
        # Enforce RR from config dynamically
        rr = self.risk_manager.validate_rr_ratio(entry, sl, tp1)
        if rr < config.MIN_RR_RATIO:
            # We allow the trade executor to fix the RR if it's close, but reject if it's fundamentally wrong
            if rr < 1.0:
                reason = f"Hard Filter: Fundamental RR {rr:.2f} is too poor. Minimum 1:{config.MIN_RR_RATIO} required."
                log_warning(reason)
                self.last_rejection_reason = reason
                return False
            
        # ── 4. TECHNICAL INTEGRITY ──
        if action == "BUY":
            if sl >= entry:
                reason = f"Technical Error: BUY SL ({sl}) must be lower than entry ({entry})"
                self.last_rejection_reason = reason
                return False
        else: # SELL
            if sl <= entry:
                reason = f"Technical Error: SELL SL ({sl}) must be higher than entry ({entry})"
                self.last_rejection_reason = reason
                return False
            
        return True
