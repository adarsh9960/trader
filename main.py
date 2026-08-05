import sys
import os

# Parse command line argument --account before importing other modules
active_account = "1"
for i, arg in enumerate(sys.argv):
    if arg == "--account" and i + 1 < len(sys.argv):
        active_account = sys.argv[i + 1]
        break
os.environ["ACTIVE_ACCOUNT"] = active_account

import time
import schedule
import threading
import signal
from datetime import datetime, timezone
import MetaTrader5 as mt5
from colorama import Fore, Style
import config
from core.mt5_connector import MT5Connector
from core.indicator_engine import IndicatorEngine
from core.news_fetcher import NewsFetcher
from core.groq_brain import GroqBrain
from core.trade_executor import TradeExecutor
from core.session_manager import SessionManager
from core.risk_manager import RiskManager
from core.twitter_monitor import TwitterMonitor
from core.news_trade_manager import NewsTradeManager
from core.skill_live_engine import SkillLiveEngine
from strategy.signal_validator import SignalValidator
from strategy.gold_ai_strategy import GoldAiStrategy
from strategy.gold_fibonacci_strategy import GoldFibonacciStrategy
from utils.telegram_alerts import TelegramAlerter
from utils.logger import log_info, log_error, log_claude_decision, log_warning, log_success, get_log_buffer, clear_log_buffer
from utils.error_handler import handle_exception
import json
from dashboard.app import app as flask_app

class AurumTradingSystem:
    def __init__(self):
        self._print_banner()
        self.mt5 = MT5Connector()
        self.telegram = TelegramAlerter()
        
        signal.signal(signal.SIGINT, self._signal_handler)
        signal.signal(signal.SIGTERM, self._signal_handler)

        # 1. Connect first to ensure symbols are discovered before strategy init
        if not self.mt5.connect():
            self.telegram.send_error_alert("Failed to connect to MT5 on startup.")
            sys.exit(1)

        # 2. Initialize engines and strategies with connected state
        self.indicator_engine = IndicatorEngine()
        self.news_fetcher = NewsFetcher()
        self.groq_brain = GroqBrain()
        self.session_manager = SessionManager()
        self.risk_manager = RiskManager(self.mt5)
        self.trade_executor = TradeExecutor(self.mt5, self.telegram)
        self.signal_validator = SignalValidator(self.risk_manager)
        if getattr(config, "ACTIVE_STRATEGY", "GOLD_AI") == "GOLD_FIBONACCI":
            self.gold_strategy = GoldFibonacciStrategy(self.mt5)
        else:
            self.gold_strategy = GoldAiStrategy(self.mt5)
        self.twitter_monitor = TwitterMonitor(self.groq_brain, self._handle_twitter_signal)
        self.news_trade_manager = NewsTradeManager(
            news_fetcher=self.news_fetcher,
            mt5=self.mt5,
            trade_executor=self.trade_executor,
            telegram=self.telegram,
            indicator_engine=self.indicator_engine,
            groq_brain=self.groq_brain,
        )
        # Realtime multi-skill scanner — fires market orders the instant a setup appears
        self.skill_live_engine = SkillLiveEngine(
            mt5_connector=self.mt5,
            trade_executor=self.trade_executor,
            telegram=self.telegram,
            risk_manager=self.risk_manager,
        )
        self.is_running = True
        self.auto_analyze = True
        self.last_trade_times = {}  # Track last trade per symbol and direction: {"XAUUSD_BUY": timestamp}

        # ── Token-saver: only call Groq when market signal actually changes ──
        # Stores a short fingerprint of key indicator values per symbol.
        # Groq is skipped (indicator engine result reused) when unchanged.
        self._last_signal_fingerprint = {}   # {symbol: fingerprint_str}
        self._last_ai_decision         = {}   # {symbol: decision_dict}

        from datetime import datetime
        self.last_cycle_day = datetime.now().date()

        # ── Background news cache: refreshes every 5 min so the main loop never blocks ──
        self._news_context_cache = {}          # always available instantly
        self._news_cache_lock    = threading.Lock()
        self._start_news_refresh_thread()
        
        term = mt5.terminal_info()
        if term and not term.trade_allowed:
            msg = "⚠️ <b>ALGO TRADING IS DISABLED!</b>\n\nPlease click the 'Algo Trading' button in MT5 terminal."
            log_warning(msg)
            self.telegram._send_message(msg)

    def _start_news_refresh_thread(self):
        """Runs news fetching in the background every 5 minutes while market is open.
        When market is closed: sleeps only — zero Groq / news-AI tokens.
        On-demand news for Telegram questions is fetched in handle_telegram_commands.
        """
        def _worker():
            logged_closed = False
            while self.is_running:
                try:
                    # Token saver: no background news AI while market closed
                    if not self.session_manager.is_market_open():
                        if not logged_closed:
                            log_info(
                                "⏸ Background news/AI paused (market closed). "
                                "Tokens only when you ask on Telegram."
                            )
                            logged_closed = True
                        for _ in range(60):
                            if not self.is_running or self.session_manager.is_market_open():
                                break
                            time.sleep(1)
                        continue

                    logged_closed = False
                    fresh = self.news_fetcher.get_news_context_for_ai()
                    if fresh:
                        try:
                            # Analyze news context using AI only while market is open
                            ai_details = self.groq_brain.analyze_news(fresh)
                            fresh["ai_news_details"] = ai_details
                        except Exception as ai_err:
                            fresh["ai_news_details"] = f"AI news analysis unavailable: {ai_err}"
                    with self._news_cache_lock:
                        self._news_context_cache = fresh
                except Exception as e:
                    log_warning(f"Background news refresh error: {e}")
                # Refresh every 5 minutes (open market only)
                for _ in range(300):
                    if not self.is_running:
                        return
                    if not self.session_manager.is_market_open():
                        break  # drop into closed-market sleep path
                    time.sleep(1)

        t = threading.Thread(target=_worker, daemon=True, name="NewsRefresher")
        t.start()
        log_info("📡 Background news refresh thread started (5 min open-market; paused when closed).")

    def _refresh_screen(self):
        """Clears the terminal and redraws the big ASCII banner + news dashboard + latest logs."""
        from colorama import Fore, Style
        from datetime import datetime
        os.system('cls')
        strategy  = getattr(config, 'ACTIVE_STRATEGY', 'GOLD_AI')
        symbol    = getattr(config, 'MT5_SYMBOL', 'XAUUSD')
        now_str   = datetime.now().strftime('%Y-%m-%d  %H:%M:%S')
        
        # ── Big ASCII Art Header ──
        banner_top = r"""  ╔══════════════════════════════════════════════════════════════╗
  ║           █████╗ ██╗   ██╗██████╗ ██╗   ██╗███╗   ███╗       ║
  ║          ██╔══██╗██║   ██║██╔══██╗██║   ██║████╗ ████║       ║
  ║          ███████║██║   ██║██████╔╝██║   ██║██╔████╔██║       ║
  ║          ██╔══██║██║   ██║██╔══██╗██║   ██║██║╚██╔╝██║       ║
  ║          ██║  ██║╚██████╔╝██║  ██║╚██████╔╝██║ ╚═╝ ██║       ║
  ║          ╚═╝  ╚═╝ ╚═════╝ ╚═╝  ╚═╝ ╚═════╝ ╚═╝     ╚═╝       ║
  ╠══════════════════════════════════════════════════════════════╣"""
        
        text_inside = f"🏆  {strategy}  │  {symbol}  │  {now_str}  🏆"
        pad_len = 60 - len(text_inside)
        left_pad = max(0, pad_len // 2)
        right_pad = max(0, pad_len - left_pad)
        middle_line = f"  ║{' ' * left_pad}{text_inside}{' ' * right_pad}║"
        banner_bottom = r"  ╚══════════════════════════════════════════════════════════════╝"
        
        print(Fore.YELLOW + Style.BRIGHT + banner_top)
        print(Fore.YELLOW + Style.BRIGHT + middle_line)
        print(Fore.YELLOW + Style.BRIGHT + banner_bottom + Style.RESET_ALL)
        print()
        
        # ── Print News Dashboard ──
        self._print_news_dashboard()
        
        # ── Buffered log lines (show last 10 to fit 640x360 window) ──
        for line in get_log_buffer()[-10:]:
            print(line)

    def _print_news_dashboard(self):
        """Prints a clean, formatted news summary dashboard in the terminal."""
        from colorama import Fore, Style
        with self._news_cache_lock:
            news_context = dict(self._news_context_cache)
            
        if not news_context:
            print(Fore.CYAN + "  📰 NEWS INTELLIGENCE: Loading news data in background..." + Style.RESET_ALL)
            print(Fore.WHITE + "  " + "─" * 62 + Style.RESET_ALL)
            print()
            return

        # 1. Economic Bias and Geopolitical Risk status
        econ_bias = news_context.get("gold_news_bias", "NEUTRAL")
        bias_color = Fore.YELLOW
        if "BULLISH" in econ_bias:
            bias_color = Fore.GREEN
        elif "BEARISH" in econ_bias:
            bias_color = Fore.RED
            
        geo_risk = news_context.get("geopolitical_risk", {})
        geo_score = geo_risk.get("score", 0.0)
        geo_status = geo_risk.get("status", "LOW")
        geo_color = Fore.GREEN
        if geo_status == "EXTREME":
            geo_color = Fore.RED + Style.BRIGHT
        elif geo_status == "HIGH":
            geo_color = Fore.RED
        elif geo_status == "MEDIUM":
            geo_color = Fore.YELLOW

        print(Fore.CYAN + Style.BRIGHT + "  📰 MARKET & NEWS INTELLIGENCE" + Style.RESET_ALL)
        print(f"  ▶ Economic Bias   : {bias_color}{econ_bias}{Style.RESET_ALL}")
        print(f"  ▶ Geopolitical Risk: {geo_color}{geo_status} ({geo_score}/100){Style.RESET_ALL}")
        
        # 2. Upcoming Economic Events
        upcoming = news_context.get("upcoming_high_impact", [])
        print(Fore.WHITE + "  ▶ Upcoming Economic News (Next 24h):" + Style.RESET_ALL)
        if upcoming:
            for e in upcoming[:3]:  # Show top 3
                min_away = e.get('minutes_away')
                time_str_display = ""
                try:
                    # Clean UTC timestamp
                    utc_time = e.get('time_utc', '')
                    if 'T' in utc_time:
                        time_part = utc_time.split('T')[1][:5]
                        time_str_display = f"{time_part} UTC"
                    else:
                        time_str_display = utc_time[:10]
                except:
                    time_str_display = e.get('time_utc', '')

                time_away_str = f"in {min_away}m" if min_away is not None else "today"
                is_crit = " 🚨" if e.get("is_gold_critical") else ""
                
                impact = e.get('impact', 'HIGH')
                impact_color = Fore.RED if impact == 'HIGH' else Fore.YELLOW
                impact_tag = f"[{impact}]"
                print(f"    - {time_str_display} ({time_away_str}) {impact_color}{impact_tag}{Style.RESET_ALL} {e['event']}{is_crit}")
        else:
            print(f"    - {Fore.WHITE}No high/medium economic news in the next 24h.{Style.RESET_ALL}")
            
        # 3. AI Insights
        ai_details = news_context.get("ai_news_details")
        if ai_details:
            import re
            bias_header = "NEUTRAL"
            bias_text = ai_details
            
            # Parse overall bias header from AI response
            match = re.match(r"^OVERALL BIAS:\s*(BULLISH|BEARISH|NEUTRAL)", ai_details, re.IGNORECASE)
            if match:
                bias_header = match.group(1).upper()
                bias_text = re.sub(r"^OVERALL BIAS:\s*(BULLISH|BEARISH|NEUTRAL)\s*\n*", "", ai_details, flags=re.IGNORECASE).strip()
            
            bias_color = Fore.YELLOW
            bias_icon = "↔️"
            if bias_header == "BULLISH":
                bias_color = Fore.GREEN + Style.BRIGHT
                bias_icon = "📈"
            elif bias_header == "BEARISH":
                bias_color = Fore.RED + Style.BRIGHT
                bias_icon = "📉"
                
            print(f"  ▶ AI Market Bias  : {bias_color}{bias_header} {bias_icon}{Style.RESET_ALL}")
            print(Fore.CYAN + "  ▶ AI News Insights:" + Style.RESET_ALL)
            import textwrap
            wrapped_lines = textwrap.wrap(bias_text, width=60)
            for w_line in wrapped_lines[:8]:  # Show up to 8 lines to fully capture insights without truncation
                print(f"    {Fore.LIGHTCYAN_EX}{w_line}{Style.RESET_ALL}")
                
        print(Fore.WHITE + "  " + "─" * 62 + Style.RESET_ALL)
        print()

    def _handle_twitter_signal(self, tweet_data):
        """Callback for TwitterMonitor when a high-impact geopolitical event is detected."""
        gold_symbol = config.MT5_SYMBOL
        
        # Cooldown check for emergency trades too
        now = time.time()
        action = tweet_data["decision"]
        cooldown_sec = getattr(config, "COOLDOWN_MINUTES", 15) * 60
        
        if f"{gold_symbol}_{action}" in self.last_trade_times:
            if now - self.last_trade_times[f"{gold_symbol}_{action}"] < cooldown_sec:
                log_info(f"Geopolitical signal {action} ignored due to COOLDOWN.")
                return

        account = self.mt5.get_account_info()
        if not account: return

        log_success(f"Executing emergency market order based on Geopolitical event: {tweet_data['source']}")
        
        tick = self.mt5.get_current_price(gold_symbol)
        if not tick: return
        
        price_data = self.mt5.get_all_timeframe_data(gold_symbol)
        indicators = self.indicator_engine.calculate_all(
            price_data.get("m1"), price_data.get("m5"), price_data.get("m10"), price_data.get("m15"), 
            price_data.get("m30"), price_data.get("h1"), 
            price_data.get("h4"), price_data.get("daily"), symbol=gold_symbol
        )
        atr = indicators.get("atr_14_h1", 5.0)
        action = tweet_data["decision"]
        current_price = tick["ask"] if action == "BUY" else tick["bid"]
        
        decision = {
            "decision": action,
            "trade_details": {
                "order_type": "MARKET",
                "entry": current_price,
                "sl": current_price - 3 * atr if action == "BUY" else current_price + 3 * atr,
                "tp1": current_price + 3 * atr if action == "BUY" else current_price - 3 * atr
            },
            "confidence": {"score": 100, "primary_reasons": [f"Geopolitical Event: {tweet_data['source']}"]}
        }
        
        res = self.trade_executor.execute_trade(decision, account, atr, symbol=gold_symbol, indicators=indicators)
        if res.get("success"):
            self.telegram._send_message(
                f"🚨 <b>GEOPOLITICAL EVENT DETECTED</b> 🚨\n\n"
                f"Source: <b>{tweet_data['source']}</b>\n"
                f"Action: <b>{action} {gold_symbol}</b>\n"
                f"Reason: <i>{tweet_data['reasoning']}</i>\n\n"
                f"✅ Emergency Trade Executed. Ticket: <code>{res['ticket']}</code>\n\n"
                f"Tweet text: \"{tweet_data['tweet_text']}\""
            )
        else:
            self.telegram._send_message(f"🚨 Geopolitical event detected but trade failed: {res.get('error')}")

    def _print_banner(self):
        print(f"{Fore.RED}═══════════════════════════════════════════════════════════════════\n        📊 ITZ ADARSH GOLD SURVIVAL SNIPER 📊\n═══════════════════════════════════════════════════════════════════{Style.RESET_ALL}")

    def _build_aurum_spec_input(self, account, tick, price_data, indicators, dxy, news, upcoming_events, open_positions, todays_trades) -> dict:
        """
        Convert internal data to the EXACT input schema expected by the AURUM-AI spec (Section 9).
        """
        current_price = (tick or {}).get("bid") or (tick or {}).get("ask") or 0
        # Use available OHLCV
        def to_simple_ohlc(df, n=30):
            if df is None or len(df) == 0:
                return []
            cols = [c for c in ["open","high","low","close","volume"] if c in df.columns]
            if len(cols) < 4:
                return []
            return df[cols].tail(n).values.tolist()

        ohlcv = {
            "weekly": to_simple_ohlc(price_data.get("weekly"), 10),
            "daily": to_simple_ohlc(price_data.get("daily"), 30),
            "h4": to_simple_ohlc(price_data.get("h4"), 40),
            "h1": to_simple_ohlc(price_data.get("h1"), 50),
            "m15": to_simple_ohlc(price_data.get("m15"), 50),
        }

        # Map indicators (best effort)
        ind_calc = {
            "rsi_14_h1": indicators.get("rsi_14_h1") or indicators.get("rsi", 50),
            "macd_h1": indicators.get("macd_h1", {"macd": 0, "signal": 0, "histogram": 0}),
            "atr_14_h1": indicators.get("atr_14_h1") or indicators.get("atr", 8.0),
            "ema_9": indicators.get("ema_9", 0),
            "ema_21": indicators.get("ema_21", 0),
            "ema_50": indicators.get("ema_50", 0),
            "ema_200": indicators.get("ema_200", 0),
            "bb_upper": indicators.get("bb_upper", current_price + 15),
            "bb_middle": indicators.get("bb_middle", current_price),
            "bb_lower": indicators.get("bb_lower", current_price - 15),
            "adx": indicators.get("adx_14_h1", indicators.get("adx", 22)),
            "plus_di": indicators.get("plus_di", 25),
            "minus_di": indicators.get("minus_di", 20),
            "vwap": indicators.get("vwap", current_price),
            "obv_trend": indicators.get("obv_trend", "RISING"),
            "stoch_rsi_k": indicators.get("stoch_rsi_k", 50),
            "stoch_rsi_d": indicators.get("stoch_rsi_d", 50),
            "volume_current": indicators.get("volume_current", 10000),
            "volume_ma_20": indicators.get("volume_ma_20", 10000),
        }

        return {
            "account_balance": float((account or {}).get("balance", 10000)),
            "trades_taken_today": len([t for t in (todays_trades or []) if t]),
            "current_time_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
            "symbol": "XAUUSD",
            "current_price": round(float(current_price), 2),
            "spread_pips": 3,
            "ohlcv_data": ohlcv,
            "indicators_calculated": ind_calc,
            "dxy_data": {
                "current": dxy.get("current", 103.5) if isinstance(dxy, dict) else 103.5,
                "change_percent_24h": dxy.get("change_percent_24h", 0) if isinstance(dxy, dict) else 0,
                "trend_h4": dxy.get("trend", "NEUTRAL") if isinstance(dxy, dict) else "NEUTRAL",
            },
            "news_feed": [{"time": n.get("time"), "headline": n.get("title", n.get("headline", "")), "impact": n.get("impact", "MEDIUM"), "sentiment": n.get("sentiment", "NEUTRAL")} for n in (news or [])[:3]],
            "upcoming_news": [{"time": e.get("time"), "event": e.get("event", ""), "impact": e.get("impact", "HIGH")} for e in (upcoming_events or [])[:3]],
            "open_positions": open_positions or [],
            "todays_pnl_percent": 0.0,
        }

    def _is_internet_connected(self):
        """Checks for internet connectivity by pinging Google DNS."""
        try:
            import requests
            requests.get("https://8.8.8.8", timeout=3)
            return True
        except:
            return False

    def _full_restart(self):
        """Attempts a full system reconnection and restart of MT5."""
        log_warning("Internet/Connection loss detected. Attempting full system restart...")
        try:
            self.mt5.disconnect()
            time.sleep(2)
            if self.mt5.connect():
                log_success("System reconnected successfully after disruption.")
                self.telegram._send_message("🔄 <b>SYSTEM RECONNECTED:</b> Connectivity restored, MT5 session active.")
                # Reset strategy state if needed
                if getattr(config, "ACTIVE_STRATEGY", "GOLD_AI") == "GOLD_FIBONACCI":
                    self.gold_strategy = GoldFibonacciStrategy(self.mt5)
                else:
                    self.gold_strategy = GoldAiStrategy(self.mt5)
                return True
        except Exception as e:
            log_error(f"Restart attempt failed: {e}")
        return False

    def _signal_handler(self, sig, frame):
        log_warning("Stopping system...")
        self.is_running = False
        try:
            if hasattr(self, "news_trade_manager"):
                self.news_trade_manager.stop()
            if hasattr(self, "skill_live_engine"):
                self.skill_live_engine.stop()
            self.telegram.send_system_stop()
            self.mt5.disconnect()
            # Removed taskkill to keep MT5 running in background
        except: pass
        log_info("System stopped.")
        os._exit(0)

    def update_dashboard_data(self, decision, account, todays_trades):
        data = {"account": account, "decision": decision, "todays_trades": len(todays_trades), "last_update": time.time()}
        try:
            cache_file = os.path.join(config.DATA_DIR, "market_cache.json")
            with open(cache_file, "w") as f: json.dump(data, f)
        except: pass

    def _make_signal_fingerprint(self, indicators: dict, indicator_decision: dict) -> str:
        """
        Creates a short hash of the key signal fields that would cause Groq to
        return a different decision. Groq is only called when this hash changes.

        Fingerprinted fields (deliberately narrow — we want to skip Groq only
        when the market is *truly* flat/unchanged):
          • SMC trends on H1/M15/M5/M1
          • BOS / CHoCH flags on M5 and M1
          • Liquidity sweep flags
          • FVG / OB retest flags
          • Killzone zone name
          • Premium/Discount zone
          • The indicator-engine's own decision (BUY/HOLD/SELL)
        """
        smc_h1  = indicators.get("smc_h1",  {})
        smc_m15 = indicators.get("smc_m15", {})
        smc_m5  = indicators.get("smc_m5",  {})
        smc_m1  = indicators.get("smc_m1",  {})
        killzone = indicators.get("killzone", {})
        pd_info  = indicators.get("premium_discount", {})

        fields = (
            smc_h1.get("trend"),
            smc_m15.get("trend"),
            smc_m5.get("trend"),
            smc_m5.get("bos"),
            smc_m5.get("choch"),
            smc_m5.get("buy_sweep"),
            smc_m5.get("sell_sweep"),
            smc_m5.get("buy_fvg_retest"),
            smc_m5.get("sell_fvg_retest"),
            smc_m5.get("buy_ob_retest"),
            smc_m5.get("sell_ob_retest"),
            smc_m1.get("choch"),
            smc_m1.get("buy_sweep"),
            smc_m1.get("sell_sweep"),
            smc_m1.get("buy_fvg_retest"),
            smc_m1.get("sell_fvg_retest"),
            killzone.get("zone"),
            killzone.get("active"),
            pd_info.get("zone"),
            indicator_decision.get("decision"),
        )
        return str(hash(fields))

    def run_analysis_cycle(self):
        # ── Clear old logs and refresh screen at the start of each new analysis cycle ──
        clear_log_buffer()
        self._refresh_screen()

        from datetime import datetime
        current_day = datetime.now().date()
        if hasattr(self, 'last_cycle_day') and current_day != self.last_cycle_day:
            log_info(f"New day detected: {current_day}. Resetting daily trading target state.")
            self.auto_analyze = True
            self.last_cycle_day = current_day

        if not self.is_running or not self.auto_analyze: return
        
        try:
            account = self.mt5.get_account_info()
            todays_trades = self.mt5.get_todays_trades()

            # ── Check Session Manager Rules (Asian session, Late NY, News blackout, Circuit breaker) ──
            with self._news_cache_lock:
                news_context = dict(self._news_context_cache)
            is_news_blackout = news_context.get("news_blackout", False)
            circuit_breaker = self.risk_manager.check_circuit_breaker(todays_trades)

            session_check = self.session_manager.should_trade_now(
                todays_trades_count=len(todays_trades),
                is_news_blackout=is_news_blackout,
                circuit_breaker=circuit_breaker
            )
            if not session_check["allowed"]:
                log_info(f"Skipping cycle: {session_check['reason']}")
                return
            
            # ── CHECK DAILY PROFIT TARGET (1.0%) ──
            account_size = account.get("balance", config.FUNDED_AMOUNT)
            max_profit_usd = account_size * (config.DAILY_PROFIT_TARGET_PERCENT / 100)
            
            closed_trades = [t for t in todays_trades if t.get('direction') == "CLOSE"]
            daily_profit = sum(t.get('profit', 0) for t in closed_trades)
            
            if daily_profit >= max_profit_usd:
                msg = f"🏆 <b>DAILY GOAL REACHED!</b>\nProfit: <b>${daily_profit:,.2f}</b>\nTarget: <b>${max_profit_usd:,.2f}</b>\n\nSystem continues trading to maximize profitability. 🚀"
                log_success(msg)
                # self.telegram._send_message(msg) # Only notify once or use a flag
                # self.auto_analyze = True # Keep trading


            log_info("Starting Multi-Symbol analysis cycle...")
            compliance_report = self.risk_manager.get_compliance_report(account, todays_trades)
            if compliance_report.get("is_breached", False):
                log_warning("⚠️ Daily loss limit or overall drawdown limit breached! Halting trading and skipping analysis cycle.")
                return
            focus_mode = self.risk_manager.get_focus_mode(account)

            # Iterate through all discovered symbols (Gold, Oil, USDT)
            for symbol in self.mt5.discovered_symbols:
                log_info(f"Analyzing {symbol}...")
                
                # 1. Real-time Monitoring for current symbol positions
                open_positions = self.mt5.get_open_positions(symbol, only_bot_trades=False)
                
                # Fetch fresh data for reversal check and signal calculation
                price_data = self.mt5.get_all_timeframe_data(symbol)
                current_tick = self.mt5.get_current_price(symbol)
                
                if not price_data or not current_tick:
                    log_error(f"Failed to fetch market data for {symbol}.")
                    continue

                indicators = self.indicator_engine.calculate_all(
                    price_data.get("m1"), price_data.get("m5"), price_data.get("m10"), price_data.get("m15"), 
                    price_data.get("m30"), price_data.get("h1"), 
                    price_data.get("h4"), price_data.get("daily"), symbol=symbol
                )

                if open_positions:
                    # ── DYNAMIC REVERSAL EXIT ──
                    now_ts = time.time()
                    for pos in open_positions:
                        # User requested: Do not close trade within minimum hold time
                        open_time_ts = pos["time"]
                        duration_seconds = now_ts - open_time_ts
                        
                        if duration_seconds > getattr(config, "MIN_HOLD_TIME_SECONDS", 120):
                            rev = self.gold_strategy.check_reversal(symbol, pos['direction'], price_data, indicators)
                            if rev.get("detected"):
                                log_warning(f"🛑 REVERSAL DETECTED for {symbol}: {rev['reason']}. Closing trade...")
                                if self.mt5.close_position(pos['ticket']):
                                    self.trade_executor._notify_closed_trade(pos['ticket'], pos['profit'], pos['lots'], f"Reversal: {rev['reason']}")
                    
                    self.trade_executor.manage_open_trades(open_positions)

                # ── Capacity & Cooldown Checks (Calculated whether positions exist or not) ──
                bot_positions = [p for p in open_positions if p.get("magic") == self.mt5.magic_number] if open_positions else []
                bot_buys = [p for p in bot_positions if p["direction"] == "BUY"]
                bot_sells = [p for p in bot_positions if p["direction"] == "SELL"]
                
                # Check for Pending Orders (Limit Orders waiting for pullback)
                pending_orders = mt5.orders_get(symbol=symbol)
                bot_pending = [o for o in pending_orders if o.magic == self.mt5.magic_number] if pending_orders else []
                bot_pending_buys = [o for o in bot_pending if o.type == mt5.ORDER_TYPE_BUY_LIMIT]
                bot_pending_sells = [o for o in bot_pending if o.type == mt5.ORDER_TYPE_SELL_LIMIT]
                
                now = time.time()
                cooldown_sec = getattr(config, "COOLDOWN_MINUTES", 15) * 60

                in_buy_cooldown = (
                    f"{symbol}_BUY" in self.last_trade_times
                    and now - self.last_trade_times[f"{symbol}_BUY"] < cooldown_sec
                )
                in_sell_cooldown = (
                    f"{symbol}_SELL" in self.last_trade_times
                    and now - self.last_trade_times[f"{symbol}_SELL"] < cooldown_sec
                )

                # Capacity includes both active AND pending trades
                buy_capacity  = (len(bot_buys) + len(bot_pending_buys)) < 1 and not in_buy_cooldown
                sell_capacity = (len(bot_sells) + len(bot_pending_sells)) < 1 and not in_sell_cooldown

                # ── News context: read from background cache (non-blocking, instant) ──
                with self._news_cache_lock:
                    news_context = dict(self._news_context_cache)  # shallow copy, thread-safe
                news = news_context.get("gdelt_headlines", []) + news_context.get("rss_headlines", [])
                events = news_context.get("upcoming_high_impact", [])
                dxy = self.news_fetcher.get_dxy_data()

                # ── 4. Build indicator-based signal first (always free) ──
                indicator_decision = self.gold_strategy.calculate_signal(
                    symbol, price_data, indicators=indicators, news_context=news_context
                )

                # ── 4a. Signal fingerprint: skip Groq when market is unchanged ──
                fingerprint = self._make_signal_fingerprint(indicators, indicator_decision)
                use_cached  = (
                    symbol in self._last_signal_fingerprint
                    and self._last_signal_fingerprint[symbol] == fingerprint
                    and symbol in self._last_ai_decision
                )

                if getattr(config, "USE_GOLD_AI_INDICATOR", False):
                    # ── Pure indicator mode — no AI token spend at all ──
                    decision = indicator_decision
                    log_info(f"[{getattr(config, 'ACTIVE_STRATEGY', 'GOLD_AI')} INDICATOR MODE] {symbol}: {decision.get('decision')} (score={decision.get('smc_score', '?')})")

                elif use_cached:
                    # ── Market unchanged — reuse last AI decision to save tokens ──
                    decision = self._last_ai_decision[symbol]
                    log_info(f"[TOKEN SAVED] {symbol}: signal unchanged, reusing last AI decision ({decision.get('decision')})")

                else:
                    # ── Call Groq (or Ollama fallback) ──
                    payload = self.groq_brain.build_market_payload(
                        account, price_data, indicators, news, events, dxy,
                        open_positions, todays_trades, focus_mode, compliance_report,
                        news_context=news_context
                    )
                    ai_decision = self.groq_brain.analyze(payload)

                    # ── NEW: Optional full AURUM-AI spec engine (pure python, follows user prompt exactly) ──
                    if getattr(config, "USE_AURUM_SPEC_ENGINE", False):
                        try:
                            spec_input = self._build_aurum_spec_input(
                                account, current_tick, price_data, indicators, dxy, news, events, open_positions, todays_trades
                            )
                            ai_decision = self.groq_brain.analyze_aurum_spec(spec_input)
                            log_info("Using AURUM-AI full spec engine (pure Python)")
                        except Exception as spec_err:
                            log_warning(f"AURUM spec engine error, using legacy: {spec_err}")

                    # ── Brainless fallback: if ALL AI sources failed, use indicators ──
                    ai_failed = (
                        not ai_decision
                        or ai_decision.get("_source", "") in ("ollama:failed", "")
                        or (ai_decision.get("decision") == "HOLD"
                            and "error" in ai_decision.get("reasoning_summary", "").lower())
                    )
                    if ai_failed and getattr(config, "BRAINLESS_FALLBACK_ENABLED", True):
                        log_warning(
                            f"⚠️ All AI sources failed for {symbol}. "
                            "Falling back to pure indicator engine (BRAINLESS MODE). "
                            "Set BRAINLESS_FALLBACK_ENABLED=False in config.py to disable."
                        )
                        decision = indicator_decision
                        decision["_source"] = "indicator:brainless_fallback"
                    elif ai_failed:
                        log_warning(f"⚠️ All AI sources failed for {symbol} and BRAINLESS_FALLBACK_ENABLED=False. Holding.")
                        decision = ai_decision  # Will be HOLD with error reasoning
                    else:
                        decision = ai_decision
                        # Cache successful AI result + fingerprint
                        self._last_signal_fingerprint[symbol] = fingerprint
                        self._last_ai_decision[symbol]         = ai_decision

                    # Normalize new AURUM spec format (trade_setup) -> legacy expected (trade_details)
                    if decision and "trade_setup" in decision and "trade_details" not in decision:
                        ts = decision["trade_setup"]
                        decision["trade_details"] = {
                            "order_type": ts.get("entry_type", "MARKET"),
                            "entry": ts.get("entry_price", decision.get("current_price", 0)),
                            "sl": ts.get("stop_loss", 0),
                            "tp1": ts.get("take_profit_1", 0),
                            "tp2": ts.get("take_profit_2", 0),
                            "tp3": ts.get("take_profit_3", 0),
                            "rr_ratio": ts.get("risk_reward_ratio", "1:2"),
                            "lot_multiplier": 1,
                            "max_positions": 1,
                            "position_size_lots": ts.get("position_size_lots", 0.01),
                            "risk_percent": ts.get("risk_percent", "2%"),
                            "kill_zone_entry": ts.get("kill_zone_entry", False),
                        }
                        if decision.get("decision") in ["BUY", "SELL"]:
                            decision["direction"] = decision["decision"]

                if decision and decision.get("decision") in ["BUY", "SELL"]:
                    src = decision.get("_source", "ai")
                    log_info(f"Decision for {symbol}: {decision['decision']} [src={src}]")
                    self.telegram.send_thinking(
                        decision["decision"],
                        decision.get("confidence", {}).get("score", 0),
                        decision.get("reasoning_summary", "")
                    )

                    if self.signal_validator.validate(decision, current_tick, indicators):
                        trade_dir = decision.get("decision")
                        if trade_dir == "BUY" and not buy_capacity:
                            if len(bot_pending_buys) > 0:
                                log_info(f"{symbol}: BUY signal valid. Waiting for entry (LIMIT order is active).")
                            else:
                                log_info(f"{symbol}: BUY signal valid. Waiting for 15m cooldown to reset.")
                        elif trade_dir == "SELL" and not sell_capacity:
                            if len(bot_pending_sells) > 0:
                                log_info(f"{symbol}: SELL signal valid. Waiting for entry (LIMIT order is active).")
                            else:
                                log_info(f"{symbol}: SELL signal valid. Waiting for 15m cooldown to reset.")
                        else:
                            # Use M5 ATR for scalping to ensure tighter, more achievable TP targets
                            atr = indicators.get("atr_14_m5", indicators.get("atr_14_h1", 1.0))
                            res = self.trade_executor.execute_trade(
                                decision, account, atr, symbol=symbol, indicators=indicators
                            )
                            if res.get("success"):
                                self.last_trade_times[f"{symbol}_{decision['decision']}"] = time.time()
                                # ✉️ Notify on EVERY executed trade — BUY or SELL, AI or brainless
                                td = decision.get("trade_details", {})
                                self.telegram.send_trade_alert(
                                    decision,
                                    lots=res.get("lots", 0.0),
                                    entry=td.get("entry", res.get("execution_price", 0)),
                                    sl=td.get("sl", 0),
                                    tp1=td.get("tp1", 0),
                                    tp2=td.get("tp2", td.get("tp1", 0)),
                                )
                    else:
                        self.telegram.send_rejected_alert(
                            decision, self.signal_validator.last_rejection_reason
                        )

                elif decision and decision.get("decision") == "HOLD":
                    log_info(f"Decision: HOLD {symbol}.")
                    if symbol == config.MT5_SYMBOL:
                        self.telegram.send_hold_alert(decision)

            # Update dashboard for the primary symbol
            self.update_dashboard_data({}, account, todays_trades)
            
        except Exception as e:
            handle_exception(e, "Analysis Cycle")

    def _build_telegram_briefing(self, hours_news: int = 5) -> dict:
        """S/R zones, next buy/sell, 5h news — works even when market is closed."""
        from core.market_briefing import build_market_briefing
        return build_market_briefing(
            mt5_connector=self.mt5,
            news_fetcher=self.news_fetcher,
            indicator_engine=self.indicator_engine,
            symbol=config.MT5_SYMBOL,
            hours_news=hours_news,
        )

    def handle_telegram_commands(self):
        updates = self.telegram.get_updates()
        for update in updates:
            if "message" not in update: continue
            msg = update["message"]
            text = msg.get("text", "")
            text_lower = text.lower().strip()
            if str(msg["chat"]["id"]) != str(self.telegram.personal_chat_id): continue

            # Strip @botname suffix (e.g. /help@MyBot)
            if text_lower.startswith("/") and "@" in text_lower:
                text_lower = text_lower.split("@", 1)[0]
            # First token only for commands with args
            cmd = text_lower.split()[0] if text_lower else ""

            if cmd in ("/start", "/help", "/menu", "/commands"):
                self.telegram._send_message(self.telegram.help_text())
            elif cmd == "/balance":
                acc = self.mt5.get_account_info()
                if acc:
                    self.telegram._send_message(
                        f"💵 Balance: <b>${acc['balance']:,.2f}</b>\n"
                        f"💎 Equity: <b>${acc['equity']:,.2f}</b>\n"
                        f"📈 Floating: <b>${acc.get('profit', 0):,.2f}</b>"
                    )
                else:
                    self.telegram._send_message("⚠️ Could not read account info.")
            elif cmd in ("/summary", "/status"):
                acc = self.mt5.get_account_info()
                todays_trades = self.mt5.get_todays_trades()
                if acc:
                    self.telegram.send_account_status(acc, len(todays_trades))
                else:
                    self.telegram._send_message("⚠️ Could not read account status.")
            elif cmd == "/positions":
                try:
                    lines = ["📋 <b>OPEN POSITIONS</b>\n"]
                    total = 0
                    for sym in (getattr(self.mt5, "discovered_symbols", None) or [config.MT5_SYMBOL]):
                        pos = self.mt5.get_open_positions(sym, only_bot_trades=False) or []
                        for p in pos:
                            total += 1
                            side = p.get("type") or p.get("direction") or "?"
                            ticket = p.get("ticket", "?")
                            lots = p.get("volume") or p.get("lots") or "?"
                            profit = p.get("profit", 0)
                            entry = p.get("price_open") or p.get("entry") or "?"
                            lines.append(
                                f"#{ticket} <b>{side}</b> {sym} · {lots} lots\n"
                                f"  Entry {entry} · P/L <b>${float(profit):,.2f}</b>"
                            )
                    if total == 0:
                        lines.append("<i>No open positions.</i>")
                    else:
                        lines.append(f"\nTotal: <b>{total}</b>")
                    self.telegram._send_message("\n".join(lines))
                except Exception as e:
                    log_error(f"/positions failed: {e}")
                    self.telegram._send_message(f"⚠️ Positions error: <code>{e}</code>")
            elif cmd in ("/levels", "/zones", "/sr", "/briefing"):
                try:
                    briefing = self._build_telegram_briefing(hours_news=5)
                    self.telegram._send_message(briefing["html"])
                except Exception as e:
                    log_error(f"/levels failed: {e}")
                    self.telegram._send_message(f"⚠️ Could not build levels briefing: <code>{e}</code>")
            elif cmd in ("/news", "/calendar"):
                try:
                    briefing = self._build_telegram_briefing(hours_news=5)
                    mstat = briefing.get("market_status") or {}
                    status = "🟢 OPEN" if mstat.get("open") else f"⏸ CLOSED (opens {mstat.get('next_open_utc', '?')})"
                    from core.market_briefing import format_upcoming_news_html
                    news_html = format_upcoming_news_html(briefing.get("news") or [], 5)
                    self.telegram._send_message(
                        f"📰 <b>UPCOMING NEWS (next 5h)</b>\nMarket: {status}\n\n{news_html}"
                    )
                except Exception as e:
                    log_error(f"/news failed: {e}")
                    self.telegram._send_message(f"⚠️ Could not load news: <code>{e}</code>")
            elif cmd == "/market":
                try:
                    mstat = self.session_manager.market_status()
                    if mstat.get("open"):
                        self.telegram._send_message(
                            f"🟢 <b>MARKET OPEN</b>\n"
                            f"Session: <b>{mstat.get('session', '?')}</b>\n"
                            f"Now: {mstat.get('now_utc')}\n"
                            f"Hours: Sun 22:00 → Fri 22:00 UTC"
                        )
                    else:
                        sec = int(mstat.get("seconds_to_open") or 0)
                        self.telegram._send_message(
                            f"⏸ <b>MARKET CLOSED</b>\n"
                            f"Opens: <b>{mstat.get('next_open_utc')}</b>\n"
                            f"Wait: ~{sec // 3600}h {(sec % 3600) // 60}m\n"
                            f"Now: {mstat.get('now_utc')}\n\n"
                            f"<i>Auto AI paused. Ask a question or use /levels /news.</i>"
                        )
                except Exception as e:
                    self.telegram._send_message(f"⚠️ Market status error: <code>{e}</code>")
            elif cmd == "/price":
                try:
                    tick = self.mt5.get_current_price(config.MT5_SYMBOL)
                    if tick:
                        self.telegram._send_message(
                            f"💰 <b>{config.MT5_SYMBOL}</b>\n"
                            f"Bid: <b>{tick.get('bid')}</b>\n"
                            f"Ask: <b>{tick.get('ask')}</b>\n"
                            f"Spread: <b>{round(float(tick.get('ask', 0)) - float(tick.get('bid', 0)), 3)}</b>"
                        )
                    else:
                        # Fallback last H1 close when market closed / no tick
                        briefing = self._build_telegram_briefing(hours_news=1)
                        px = (briefing.get("levels") or {}).get("price")
                        self.telegram._send_message(
                            f"💰 <b>{config.MT5_SYMBOL}</b>\n"
                            f"Last: <b>{px}</b>\n"
                            f"<i>(no live tick — market may be closed)</i>"
                        )
                except Exception as e:
                    self.telegram._send_message(f"⚠️ Price error: <code>{e}</code>")
            elif cmd == "/analyze":
                if not self.session_manager.is_market_open():
                    # Still give levels + news; full cycle waits for open
                    try:
                        briefing = self._build_telegram_briefing(hours_news=5)
                        self.telegram._send_message(
                            "⏸ <b>Market closed</b> — full auto-cycle waits for open.\n"
                            "Here is the current briefing from last bars:\n\n"
                            + briefing["html"]
                        )
                    except Exception as e:
                        self.telegram._send_message(
                            f"⏸ Market closed. Opens {self.session_manager.market_status().get('next_open_utc')}. "
                            f"(Briefing error: {e})"
                        )
                else:
                    self.telegram._send_message("⚙️ Running full market analysis…")
                    self.run_analysis_cycle()
            elif cmd in ("/exit", "/closeall", "/close_all"):
                self.telegram._send_message("🛑 Closing all open positions…")
                self.trade_executor.close_all_positions(config.MT5_SYMBOL, reason="Manual Telegram Exit")
            elif text.strip():
                # Direct Chat with AI Bot — only place that uses Groq while market is closed
                try:
                    acc = self.mt5.get_account_info()
                    open_positions = self.mt5.get_open_positions(config.MT5_SYMBOL, only_bot_trades=False)
                    todays_trades = self.mt5.get_todays_trades()
                    focus_mode = self.risk_manager.get_focus_mode(acc)
                    tick = self.mt5.get_current_price(config.MT5_SYMBOL)
                    funded_amount = self.risk_manager.get_funded_amount(acc)

                    # Levels + 5h calendar (local MT5 + calendar only — no Groq)
                    briefing = self._build_telegram_briefing(hours_news=5)
                    market_open = bool((briefing.get("market_status") or {}).get("open"))

                    # Extra headline/DXY APIs only while market is open (save tokens/quota when closed)
                    news = []
                    dxy = {}
                    if market_open:
                        try:
                            news = self.news_fetcher.get_gold_news()[:5]
                        except Exception:
                            news = []
                        try:
                            dxy = self.news_fetcher.get_dxy_data()
                        except Exception:
                            dxy = {}
                    
                    context = {
                        "account": {
                            "login": self.mt5.login,
                            "server": self.mt5.server,
                            "balance": acc.get("balance") if acc else 0.0,
                            "equity": acc.get("equity") if acc else 0.0,
                            "floating_profit": acc.get("profit") if acc else 0.0,
                            "free_margin": acc.get("free_margin") if acc else 0.0,
                            "currency": acc.get("currency") if acc else "USD",
                            "funded_amount": funded_amount,
                            "focus_mode": focus_mode
                        },
                        "open_positions": open_positions,
                        "todays_trades_count": len(todays_trades),
                        "todays_closed_trades": [t for t in todays_trades if t.get('direction') == "CLOSE"],
                        "market": {
                            "symbol": config.MT5_SYMBOL,
                            "dxy_index": dxy,
                            "current_tick": tick,
                            "news": news
                        },
                        "market_briefing": briefing.get("context") or {},
                        "system_status": "running" if self.is_running else "stopped",
                        "market_open": market_open,
                        "token_policy": (
                            "Market closed: this chat reply is the only Groq call; "
                            "no background AI until open."
                            if not market_open
                            else "Market open: normal auto analysis allowed."
                        ),
                    }
                    
                    # User asked a question → ONE Groq chat call (only intentional token use when closed)
                    chat_res = self.groq_brain.chat(text, context)
                    reply = chat_res.get("reply", "⚠️ No response received from AI.")

                    # When market is closed: always attach full levels + 5h news briefing
                    # so every question gets S/R, next buy/sell, and calendar.
                    if not market_open:
                        reply = (
                            f"{reply}\n\n"
                            f"──────────────\n"
                            f"{briefing.get('html', '')}"
                        )
                    self.telegram._send_message(reply)
                    
                    # Execute any requested actions (block new trades if market closed)
                    if chat_res.get("trigger_analysis"):
                        if not market_open:
                            self.telegram._send_message(
                                "⏸ Market closed — full analysis cycle will run at open. "
                                "Levels/news briefing already sent above."
                            )
                        else:
                            self.telegram._send_message("⚙️ <b>AI requested a full market analysis cycle...</b>")
                            old_auto = self.auto_analyze
                            self.auto_analyze = True
                            self.run_analysis_cycle()
                            self.auto_analyze = old_auto
                        
                    action = chat_res.get("action_to_take", "NONE").upper()
                    if action in ["BUY", "SELL"]:
                        if not market_open:
                            self.telegram._send_message(
                                f"⏸ Market closed — cannot place {action} now. "
                                f"Opens {(briefing.get('market_status') or {}).get('next_open_utc', '?')}."
                            )
                            continue
                        order_type = chat_res.get("order_type", "MARKET")
                        entry_price_requested = chat_res.get("entry_price")
                        
                        self.telegram._send_message(f"⚡ <b>AI executing a manual {order_type} {action} command...</b>")
                        if tick:
                            gold_symbol = config.MT5_SYMBOL
                            price_data = self.mt5.get_all_timeframe_data(gold_symbol)
                            indicators = self.indicator_engine.calculate_all(
                                price_data.get("m1"), price_data.get("m5"), price_data.get("m10"), price_data.get("m15"), 
                                price_data.get("m30"), price_data.get("h1"), 
                                price_data.get("h4"), price_data.get("daily"), symbol=gold_symbol
                            )
                            atr = indicators.get("atr_14_h1", 5.0)
                            current_market_price = tick["ask"] if action == "BUY" else tick["bid"]
                            entry_price = float(entry_price_requested) if entry_price_requested else current_market_price
                            
                            mock_decision = {
                                "decision": action,
                                "trade_details": {
                                    "order_type": order_type,
                                    "entry": entry_price,
                                    "sl": entry_price - 2 * atr if action == "BUY" else entry_price + 2 * atr,
                                    "tp1": entry_price + 2 * atr if action == "BUY" else entry_price - 2 * atr
                                },
                                "confidence": {"score": 100, "primary_reasons": ["Telegram Chat Request"]}
                            }
                            res = self.trade_executor.execute_trade(mock_decision, acc, atr, symbol=gold_symbol)
                            if res.get("success"):
                                if order_type == "LIMIT":
                                    self.telegram._send_message(f"✅ <b>Manual limit order placed successfully!</b> Ticket: <code>{res['ticket']}</code> at {entry_price}")
                                else:
                                    self.telegram._send_message(f"✅ <b>Manual trade executed successfully!</b> Ticket: <code>{res['ticket']}</code>")
                            else:
                                self.telegram._send_message(f"❌ <b>Manual trade execution failed:</b> {res.get('error')}")
                        else:
                            self.telegram._send_message("❌ <b>Could not retrieve current price to execute trade.</b>")
                            
                    elif action == "CLOSE_ALL":
                        self.telegram._send_message("🛑 <b>AI executing a manual CLOSE ALL command...</b>")
                        self.trade_executor.close_all_positions(config.MT5_SYMBOL, reason="Telegram Chat Action Close All")
                    
                    elif action == "MODIFY_TRADE":
                        modifications = chat_res.get("modify_details", [])
                        if modifications:
                            self.telegram._send_message(f"⚙️ <b>AI modifying {len(modifications)} trade(s)...</b>")
                            success_count = 0
                            for mod in modifications:
                                ticket = mod.get("ticket")
                                sl = mod.get("sl")
                                tp = mod.get("tp")
                                if ticket and self.mt5.modify_sl_tp(ticket, sl, tp):
                                    success_count += 1
                            
                            if success_count > 0:
                                self.telegram._send_message(f"✅ <b>Successfully modified {success_count} trade(s).</b>")
                            else:
                                self.telegram._send_message("❌ <b>Failed to modify any trades.</b> Check logs for details.")
                        else:
                            self.telegram._send_message("⚠️ <b>AI requested MODIFY_TRADE but no details were provided.</b>")
                        
                except Exception as e:
                    log_error(f"Error handling Telegram chat message: {e}")
                    # Fallback: still try to send levels + news if chat AI fails
                    try:
                        briefing = self._build_telegram_briefing(hours_news=5)
                        self.telegram._send_message(
                            f"⚠️ Chat AI error: <code>{e}</code>\n\n{briefing.get('html', '')}"
                        )
                    except Exception:
                        self.telegram._send_message(f"⚠️ Error processing request: <code>{e}</code>")

    def start_dashboard(self):
        from waitress import serve
        log_info(f"Dashboard port {config.DASHBOARD_PORT}")
        serve(flask_app, host="0.0.0.0", port=config.DASHBOARD_PORT, _quiet=True)

    def _wait_for_market_open(self):
        """Block analysis until FX/gold market is open. Telegram stays responsive."""
        status = self.session_manager.market_status()
        if status["open"]:
            return
        sec = int(status["seconds_to_open"])
        nxt = status["next_open_utc"]
        log_warning(
            f"⏸ Market CLOSED. Analysis paused until {nxt} "
            f"({sec // 3600}h {(sec % 3600) // 60}m)."
        )
        try:
            self.telegram._send_message(
                f"⏸ <b>MARKET CLOSED</b>\n"
                f"Analysis & skills paused.\n"
                f"Opens: <b>{nxt}</b>\n"
                f"Wait: ~{sec // 3600}h {(sec % 3600) // 60}m"
            )
        except Exception:
            pass

        while self.is_running and not self.session_manager.is_market_open():
            left = self.session_manager.seconds_until_market_open()
            # Wake more often near open; keep Telegram responsive
            chunk = 30 if left <= 600 else 60
            chunk = min(chunk, max(5, left if left > 0 else 5))
            for _ in range(chunk):
                if not self.is_running or self.session_manager.is_market_open():
                    break
                try:
                    self.handle_telegram_commands()
                except Exception:
                    pass
                time.sleep(1)

        if self.is_running and self.session_manager.is_market_open():
            log_success("🟢 Market OPEN — analysis starting now.")
            try:
                self.telegram._send_message(
                    "🟢 <b>MARKET OPEN</b>\nAnalysis + skills resumed. Scanning for setups…"
                )
            except Exception:
                pass
            time.sleep(2)

    def start(self):
        log_info("System Initialized.")
        try:
            import random
            self.telegram.send_system_start()
            threading.Thread(target=self.start_dashboard, daemon=True).start()
            # Red-folder news: T-5 Telegram alerts + T-1 entries (independent of analysis cycle)
            self.news_trade_manager.start()
            # All skills live: continuous scan → instant market entry on setup
            self.skill_live_engine.start()

            # If weekend / closed → wait here first (skills/news also self-gate)
            mstat = self.session_manager.market_status()
            if not mstat["open"]:
                log_info(
                    f"Market closed at start. Will wait until {mstat['next_open_utc']} "
                    f"before analysing. Auto Groq/news/twitter AI paused — "
                    f"tokens only when you ask on Telegram."
                )
            
            while self.is_running:
                # ── Refresh terminal: clear + redraw header + latest logs ──
                self._refresh_screen()

                # ── INTERNET HEARTBEAT & AUTO-RESTART ──
                if not self._is_internet_connected():
                    log_warning("Internet disconnection detected! Pausing system and waiting for reconnection...")
                    while not self._is_internet_connected():
                        time.sleep(5)
                    log_success("Internet restored. Triggering system restart...")
                    self._full_restart()

                # 1. Handle user commands first (fast response)
                self.handle_telegram_commands()

                # 1b. Market closed → wait until open, then analyse
                if not self.session_manager.is_market_open():
                    self._wait_for_market_open()
                    if not self.is_running:
                        break
                    continue  # fresh cycle right after open

                # 2. Run analysis cycle
                self.run_analysis_cycle()

                # 3. Position Management (MT5 real-time monitoring)
                for sym in self.mt5.discovered_symbols:
                    try:
                        pos = self.mt5.get_open_positions(sym, only_bot_trades=False)
                        if pos:
                            self.trade_executor.manage_open_trades(pos)
                            
                            # Real-time risk management checks when active positions exist
                            acc = self.mt5.get_account_info()
                            if acc:
                                if self.risk_manager.check_overall_loss_limit(acc) or \
                                   self.risk_manager.check_daily_loss_limit(acc, self.mt5.get_todays_trades()) or \
                                   self.risk_manager.check_floating_loss_limit(acc):
                                    log_warning("Critical risk limit breached! Closing all positions...")
                                    self.trade_executor.close_all_positions(sym, reason="Critical Risk Limit Breached")
                    except Exception as e:
                        log_error(f"Error in main loop position management: {e}")
                        continue

                # 4. Randomized Wait to save tokens and reduce Telegram spam
                wait_sec = random.randint(config.ANALYSIS_INTERVAL_MIN, config.ANALYSIS_INTERVAL_MAX)
                log_info(f"Cycle complete. Resting for {wait_sec // 60}m {wait_sec % 60}s...")
                
                # Check for Telegram commands during the wait period
                for _ in range(wait_sec):
                    if not self.is_running: break
                    self.handle_telegram_commands()
                    time.sleep(1)

        except Exception as e:
            handle_exception(e, "Main Loop")
            self._signal_handler(signal.SIGABRT, None)

if __name__ == "__main__":
    # ── Clear terminal so every run starts with a clean screen ──
    os.system('cls')

    # ── Startup Banner ──
    from datetime import datetime
    from colorama import Fore, Style, init as colorama_init
    colorama_init(autoreset=True)
    now_str = datetime.now().strftime("%Y-%m-%d  %H:%M:%S")
    print(Fore.RED + Style.BRIGHT + r"""
  ╔══════════════════════════════════════════════════════════════╗
  ║           █████╗ ██╗   ██╗██████╗ ██╗   ██╗███╗   ███╗       ║
  ║          ██╔══██╗██║   ██║██╔══██╗██║   ██║████╗ ████║       ║
  ║          ███████║██║   ██║██████╔╝██║   ██║██╔████╔██║       ║
  ║          ██╔══██║██║   ██║██╔══██╗██║   ██║██║╚██╔╝██║       ║
  ║          ██║  ██║╚██████╔╝██║  ██║╚██████╔╝██║ ╚═╝ ██║       ║
  ║          ╚═╝  ╚═╝ ╚═════╝ ╚═╝  ╚═╝ ╚═════╝ ╚═╝     ╚═╝       ║
  ╠══════════════════════════════════════════════════════════════╣
  ║        🏆  GOLD AI TRADING SYSTEM  |  XAUUSD BOT  🏆         ║
  ╚══════════════════════════════════════════════════════════════╝
""" + Style.RESET_ALL)
    print(Fore.CYAN + f"  ▶  Started at : {now_str}" + Style.RESET_ALL)
    print(Fore.GREEN + f"  ▶  Strategy   : {getattr(config, 'ACTIVE_STRATEGY', 'GOLD_AI')}" + Style.RESET_ALL)
    print(Fore.GREEN + f"  ▶  Symbol     : {getattr(config, 'MT5_SYMBOL', 'XAUUSD')}" + Style.RESET_ALL)
    print(Fore.WHITE + "  " + "─" * 62 + Style.RESET_ALL)
    print()

    AurumTradingSystem().start()
