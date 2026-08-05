from dotenv import load_dotenv; load_dotenv()
import sys, json; sys.path.insert(0, ".")
from strategy.system_prompt import AURUM_SYSTEM_PROMPT
from core.groq_brain import GroqBrain, _count_tokens

sp_tokens = _count_tokens(AURUM_SYSTEM_PROMPT)
print(f"System prompt tokens : {sp_tokens}")

sample_payload = {
    "acct": {"bal": 10000.0, "eq": 10050.0, "free": 8000.0},
    "trades": 2, "positions": [],
    "dxy": {"current_price": 104.5, "change_24h_percent": -0.3, "trend_h4": "BEARISH"},
    "news": [{"h": "Gold surges on Fed rate cut hopes", "s": "BULLISH", "i": "HIGH"}],
    "events": [{"t": "2026-05-21 14:30:00", "e": "US CPI m/m"}],
    "ind": {"rsi_14_h1": 58.2, "macd_h1": 1.3, "ema50_h1": 3310.5, "atr_14_h1": 8.5, "adx_14_h1": 28.4},
    "h4": [[3300,3315,3295,3312,1200],[3312,3325,3308,3320,980]],
    "h1": [[3315,3322,3310,3318,450],[3318,3328,3315,3325,620]],
}
user_msg = "Market data:\n" + json.dumps(sample_payload, separators=(",",":")) + "\n\nDecide. Raw JSON only."
um_tokens = _count_tokens(user_msg)

print(f"User message tokens  : {um_tokens}")
print(f"TOTAL tokens         : {sp_tokens + um_tokens}")
print(f"Max response tokens  : 512")
print(f"Grand total          : {sp_tokens + um_tokens + 512}")
print(f"Limit                : 6000")
print(f"Headroom             : {6000 - (sp_tokens + um_tokens + 512)}")
print("Imports OK")
