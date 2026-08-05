import MetaTrader5 as mt5
import os
from dotenv import load_dotenv

# ── PROJECT PATHS ──
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
LOGS_DIR = os.path.join(BASE_DIR, "logs")

# Load environment variables
load_dotenv(os.path.join(BASE_DIR, ".env"))

# Active account ID (defaults to "1")
ACTIVE_ACCOUNT = os.getenv("ACTIVE_ACCOUNT", "1")

# ── MT5 SETTINGS (Dynamically loaded based on ACTIVE_ACCOUNT) ──
MT5_LOGIN = os.getenv(f"MT5_LOGIN_{ACTIVE_ACCOUNT}", os.getenv("MT5_LOGIN"))
if MT5_LOGIN:
    try:
        MT5_LOGIN = int(MT5_LOGIN)
    except ValueError:
        pass

MT5_PASSWORD = os.getenv(f"MT5_PASSWORD_{ACTIVE_ACCOUNT}", os.getenv("MT5_PASSWORD"))
MT5_SERVER = os.getenv(f"MT5_SERVER_{ACTIVE_ACCOUNT}", os.getenv("MT5_SERVER"))
MT5_PATH = os.getenv(f"MT5_PATH_{ACTIVE_ACCOUNT}", os.getenv("MT5_PATH", r"C:\Program Files\MetaTrader 5\terminal64.exe"))

# Run MT5 terminal headless in background (hide GUI after start). Set MT5_HEADLESS=0 to show window.
MT5_HEADLESS = os.getenv("MT5_HEADLESS", "1").strip().lower() in ("1", "true", "yes", "on")

# ── UNIVERSAL SYMBOL DISCOVERY ──
# The system will automatically find the correct symbol name for your broker 
# (e.g. XAUUSD.x, GOLD.m, USOIL.pro, etc.) during startup.
MT5_SYMBOL = "XAUUSD"              # Default base symbol (XAUUSD, GOLD)
MT5_TIMEFRAMES = {
    "weekly": mt5.TIMEFRAME_W1,
    "daily": mt5.TIMEFRAME_D1,
    "h4": mt5.TIMEFRAME_H4,
    "h1": mt5.TIMEFRAME_H1,
    "m30": mt5.TIMEFRAME_M30,
    "m15": mt5.TIMEFRAME_M15,
    "m5": mt5.TIMEFRAME_M5,
    "m1": mt5.TIMEFRAME_M1
}

# ── GROQ API ──
GROQ_MODEL = "llama-3.3-70b-versatile" 
GROQ_MAX_TOKENS = 4096
MIN_CONFIDENCE_TO_TRADE = 75   


# ── FMP NEWS API ──
FMP_BASE_URL         = "https://financialmodelingprep.com"
FMP_NEWS_STOCK_URL   = f"{FMP_BASE_URL}/stable/news/stock"
FMP_NEWS_LATEST_URL  = f"{FMP_BASE_URL}/stable/news/stock-latest"
FMP_GENERAL_NEWS_URL = f"{FMP_BASE_URL}/stable/news/general-latest"
FMP_GOLD_SYMBOLS     = "GLD,GDX,IAU,USO,WTI,CL=F"
FMP_NEWS_LIMIT       = 20
FMP_NEWS_HOURS_BACK  = 6
FMP_BULLISH_KEYWORDS = ["rally", "surge", "rise", "safe haven", "rate cut", "geopolitical", "war", "crisis", "inflation high", "dollar falls", "fed pause", "gold demand", "buy", "higher", "record", "etf inflow"]
FMP_BEARISH_KEYWORDS = ["drop", "fall", "decline", "rate hike", "dollar strong", "risk on", "selloff", "dump", "hawkish", "tightening", "etf outflow", "lower"]
FMP_HIGH_IMPACT_SOURCES = {"Reuters", "Bloomberg", "Financial Times", "Wall Street Journal", "CNBC", "MarketWatch", "The Economist", "AP", "BBC Business"}


# ── SCHEDULER & SESSIONS ──
ANALYSIS_INTERVAL_MIN = 60             # Scalping speed: 60 seconds
ANALYSIS_INTERVAL_MAX = 240            # Scalping speed: 240 seconds
SKIP_ASIAN_SESSION = False            
SKIP_LATE_NY = False

# ── NEWS TRADING (Red Folder + Telegram pre-alerts) ──
NEWS_TRADE_ENABLED = True            # Enable dedicated news-trade manager thread
NEWS_TRADE_LEAD_MINUTES = 1          # Place red-folder entry exactly 1 min before drop
NEWS_ALERT_LEAD_MINUTES = 5          # Telegram pre-alert (bias/reasoning/targets) 5 min before
NEWS_TRADE_MIN_IMPACT = "HIGH"       # Only EXECUTE Red Folder (High) news
NEWS_ALERT_IMPACTS = ("HIGH", "MEDIUM")  # Pre-alert all upcoming high/medium events
NEWS_TRADE_POLL_SECONDS = 15         # Fast poll so we never miss T-5 / T-1 windows
NEWS_TRADE_WINDOW_SEC = 45           # +/- seconds around T-5 and T-1 triggers
NEWS_TRADE_MAX_LOT_MULTIPLIER = 1.5  # Scale up lots slightly for high-conviction news
NEWS_TRADE_CURRENCIES = ("USD", "EUR", "GBP", "JPY", "CAD", "AUD", "CNY", "CHF")
NEWS_TRADE_SL_ATR_MULT = 1.8         # Wider SL for news spread spikes
NEWS_TRADE_RR = 2.0                  # Target RR for news entries
NEWS_TRADE_HOLD_MINUTES = 30         # Max hold before force-close check (TP/SL still primary)
AVOID_NEWS_TRADING = False           # Set True to pause normal strategy near news
AVOID_NEWS_MINUTES_BEFORE = 3        # Tightened for scalping
AVOID_NEWS_MINUTES_AFTER = 5         # Tightened for scalping

# ── WORLD MONITOR (https://www.worldmonitor.app/docs/documentation) ──
WORLDMONITOR_API_KEY = os.getenv("WORLDMONITOR_API_KEY", os.getenv("WM_KEY", ""))
WORLDMONITOR_ENABLED = True          # Attempt WM calendar/gold intel/news digests when key set
WORLDMONITOR_CACHE_TTL_SEC = 300     # 5 min cache for WM responses

# Session Times (UTC)
SESSION_LONDON_START = 7
SESSION_NY_START = 12
SESSION_NY_END = 20 # Extended NY session
# FX/Gold market window (UTC): open Sunday 22:00 → close Friday 22:00
MARKET_OPEN_HOUR_UTC = 22
MARKET_CLOSE_HOUR_UTC = 22

# ── RISK MANAGEMENT ──
FUNDED_AMOUNT = 1500.0               # Funded amount of 1500 USD
DAILY_LOSS_LIMIT_PERCENT = 3.0       # Trailing daily drawdown limit of 3%
FLOATING_LOSS_LIMIT_PERCENT = 5.0    
OVERALL_LOSS_LIMIT_PERCENT = 4.0     # Trailing overall drawdown limit of 4%
DAILY_PROFIT_TARGET_PERCENT = 50.0    # 50% daily profit target
TRADE_TO_WIN_MODE = True             

# Dynamic Risk Settings
RISK_PER_TRADE_PERCENT = 1.0         # Risk 1% of capital per trade to survive daily drawdown
MAX_RISK_PER_TRADE_PERCENT = 5.0     # Cap limit on risk per trade
LEVERAGE = 30                        # Default account leverage (e.g. 30 for 1:30)
MARGIN_BUFFER_PERCENT = 10.0         # Keep a 10% margin buffer to prevent "No money" rejections
MIN_LOT_SIZE = 0.02                  
MAX_LOT_SIZE = 50.0                  # Allow massive lots
MAX_OPEN_POSITIONS = 5             # Increased from 1 to allow stacking trades
COOLDOWN_MINUTES = 1               # Fast re-entry for scalping (1 min cooldown)

LOT_SIZE_SCALING = 0.005             # 0.5% risk scaling
LOT_SIZE_BASE_BALANCE = 1000.0       

FIXED_LOT_SIZE = 0.01                
MAX_TRADES_PER_DAY = 50            # Increased from 2 to allow active daily trading
MAX_DAILY_LOSS_USD = 1000.0          # Increased from $80 USD to $1000 USD
SCALP_PROFIT_TARGET_USD = 0.0        
SCALPING_MODE = True                 
FORCE_MARKET_EXECUTION = True        
MAX_CONSECUTIVE_LOSSES = 5          
MIN_RR_RATIO = 3.0                   # Enforce 1:3 RR as requested

# BE & Holding logic
MIN_HOLD_TIME_SECONDS = 120          # Minimum trade hold duration is 120s
BE_TIME_SECONDS = 60                 # Very fast BE for scalping
BE_TRIGGER_POINTS = 1.5              # Allow trade room to breathe before moving to BE
BREAKEVEN_OFFSET_POINTS = 0.4        # Lock in solid profit at BE
LOW_PROFIT_EXIT_SECONDS = 0        # Disabled early exit (set to >0 to exit early if trade stalls)

# ATR Multipliers for SL/TP
ATR_SL_MULTIPLIER = 1              # Tight stop for scalping
ATR_TP_MULTIPLIER = 3.0              # Align with 1:3 RR target

# ── TRAILING STOP (MT5 STYLE) ──
TRAILING_STOP_POINTS = 2.5           
TRAILING_STOP_STEP = 0.5  

      
MAX_SL_POINTS_XAUUSD = 5.5          # Wider max SL
    
# ── CANDLE DATA ──
WEEKLY_CANDLES = 50
DAILY_CANDLES = 250
H4_CANDLES = 250
H1_CANDLES = 250
M30_CANDLES = 250
M15_CANDLES = 250
M10_CANDLES = 250
M5_CANDLES = 250
M1_CANDLES = 250

MT5_TIMEFRAMES = {
    "m1": mt5.TIMEFRAME_M1,
    "m5": mt5.TIMEFRAME_M5,
    "m10": mt5.TIMEFRAME_M10,
    "m15": mt5.TIMEFRAME_M15,
    "m30": mt5.TIMEFRAME_M30,
    "h1": mt5.TIMEFRAME_H1,
    "h4": mt5.TIMEFRAME_H4,
    "daily": mt5.TIMEFRAME_D1,
    "weekly": mt5.TIMEFRAME_W1
}

# ── DASHBOARD ──
DASHBOARD_PORT = int(os.getenv(f"DASHBOARD_PORT_{ACTIVE_ACCOUNT}", os.getenv("DASHBOARD_PORT", "5000")))
DASHBOARD_ENABLED = True

# ── WEBHOOKS ──
NEWS_WEBHOOK_URL = os.getenv("NEWS_WEBHOOK_URL", "") # URL to trigger when new news arrives
NEWS_WEBHOOK_ENABLED = True

# ── TWITTER / X GEOPOLITICAL MONITORING ──
TWITTER_MONITOR_ENABLED = True
# Target accounts for geopolitical impact on Gold/USD/Oil
TWITTER_TARGET_ACCOUNTS = ["realDonaldTrump", "WhiteHouse", "POTUS", "khamenei_ir", "IsraelMFA", "KremlinRussia_E", "StateDept"]
TWITTER_POLL_INTERVAL_SECONDS = 60  # Poll every 60 seconds

# ── GOLD AI STRATEGY CONFIG ──
USE_GOLD_AI_INDICATOR = False   # Enable the AI brain (Groq + SMC knowledge + news) by default
BRAINLESS_FALLBACK_ENABLED = True

# ── GDELT & RSS NEWS CONFIG ──
GDELT_QUERY = "gold OR xau OR usd OR geopolitical OR war OR conflict OR sanctions"
GOOGLE_NEWS_GEOPOLITICAL_QUERY = "geopolitical conflict war"

# Optional Credentials (leave empty to skip and use keyless GDELT/Google News RSS fallback)
UCDP_ACCESS_TOKEN = os.getenv("UCDP_ACCESS_TOKEN", "")
ACLED_API_KEY = os.getenv("ACLED_API_KEY", "")
ACLED_EMAIL = os.getenv("ACLED_EMAIL", "")

# ── GEOPOLITICAL RISK AND NEWS TRADING PARAMETERS ──
NEWS_TRADE_RISK_MULTIPLIER = 0.2     # Risk only 20% of standard risk per trade during news/geopolitical triggers
GEOPOLITICAL_RISK_THRESHOLD = 75.0   # Trigger safe-haven Gold buys if geopolitical risk score exceeds this

# ── STRATEGY SELECTION & FIBONACCI SETTINGS ──
ACTIVE_STRATEGY = "GOLD_FIBONACCI"   # Options: "GOLD_AI", "GOLD_FIBONACCI"
FIB_TIMEFRAME = "h4"

# ── AURUM-AI FULL SPEC ENGINE (matches user's detailed prompt) ──
USE_AURUM_SPEC_ENGINE = True   # Use pure-Python AURUM-AI (aurum_ai.py) that strictly follows the full system prompt (recommended)
# When True, main loop will call analyze_aurum_spec producing the exact mandated JSON (Section 7) from Section 9 input.
FIB_IMPULSIVE_ATR_MULT = 2.0         # Swing size must be at least this many H4 ATRs to be considered impulsive
FIB_SWING_STRENGTH = 5               # Number of bars on left and right to define a swing point

# ── TELEGRAM ALERTS ──
TELEGRAM_MIN_CONFIDENCE = 75         # Minimum confidence/safety score to send thinking/hold/rejected alerts on Telegram (e.g. 55% or 70%)

# ── REALTIME SKILL ENGINE (all skills auto-fire on setup) ──
SKILL_LIVE_ENABLED = True            # Scan skills in background when trader starts
SKILL_SCAN_INTERVAL_SEC = 5          # How often to re-scan (seconds) — near-instant
SKILL_MAX_OPEN = 1                   # Max concurrent bot skill trades
SKILL_COOLDOWN_SEC = 90              # Per-skill re-fire cooldown after a fill
SKILL_FORCE_ANY_SESSION = False      # True = allow skill entries even in Asian session
# Optional per-skill conf floors (override defaults in skill_live_engine)
SKILL_MIN_CONF = {
    "smc_liq_m1": 82,
    "tori_trendline": 80,
    "gold_h1_trendline": 86,
    "price_action_strategy": 89,
    "gold_asian_fvg": 70,
    "gold_smc_sd_liq": 75,
    "gold_15m_choch": 72,
    "ict_best_sessions": 76,
    "daily_sell_order": 80,
}
# Optional: turn individual skills off without removing code
SKILL_ENABLED = {
    "liquidity_sweep_7mms": True,
    "gold_smc_sd_liq": True,
    "gold_15m_choch": True,
    "gold_h1_trendline": True,
    "m15_liq_grab": True,
    "gold_m5_scalp": True,
    "gold_asian_fvg": True,
    "smc_liq_m1": True,
    "tori_trendline": True,
    "ict_best_sessions": True,
    "daily_sell_order": True,
    "price_action_strategy": True,
}


