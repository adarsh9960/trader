import os
import time
from dotenv import load_dotenv
import requests
import config
from utils.logger import log_error, log_info

load_dotenv()

class TelegramAlerter:
    def __init__(self):
        self.bot_token = os.getenv("TELEGRAM_BOT_TOKEN")
        self.group_chat_id = os.getenv("TELEGRAM_GROUP_ID")
        self.personal_chat_id = os.getenv("TELEGRAM_PERSONAL_ID")
        self.broadcast_chat_id = os.getenv("TELEGRAM_BRODCAST_ID")
        self.delete_url = f"https://api.telegram.org/bot{self.bot_token}/deleteMessage"
        self.message_history = [] # List of sent message IDs in personal chat
        self.max_history = 3 # Keep only last 3 messages visible
        
        # Fallback to legacy TELEGRAM_CHAT_ID if new ones aren't defined
        legacy_id = os.getenv("TELEGRAM_CHAT_ID")
        if not self.group_chat_id and legacy_id:
            self.group_chat_id = legacy_id
        if not self.personal_chat_id and legacy_id:
            self.personal_chat_id = legacy_id
            
        def format_chat_id(cid):
            if not cid:
                return cid
            cid_str = str(cid).strip()
            if cid_str.startswith("-"):
                return cid_str
            if cid_str.startswith("100"):
                return "-" + cid_str
            return "-100" + cid_str

        self.group_chat_id = format_chat_id(self.group_chat_id)
        self.broadcast_chat_id = format_chat_id(self.broadcast_chat_id)
            
        self.enabled = bool(self.bot_token and (self.group_chat_id or self.personal_chat_id or self.broadcast_chat_id))
        self.last_update_id = 0
        self._tg_fail_count = 0          # consecutive Telegram poll failures
        self._tg_backoff_until = 0       # epoch seconds — skip polling until this time
        self._commands_registered = False

        # Full bot menu (Telegram command list under the chat "/")
        self.BOT_COMMANDS = [
            {"command": "start", "description": "Start bot & welcome"},
            {"command": "help", "description": "Show all commands"},
            {"command": "menu", "description": "Show command menu"},
            {"command": "balance", "description": "Balance & equity"},
            {"command": "status", "description": "Full account status"},
            {"command": "summary", "description": "Today's trading summary"},
            {"command": "positions", "description": "List open positions"},
            {"command": "levels", "description": "S/R zones + next buy/sell"},
            {"command": "zones", "description": "Support & resistance zones"},
            {"command": "sr", "description": "Support & resistance levels"},
            {"command": "briefing", "description": "Full market briefing"},
            {"command": "news", "description": "Upcoming news (next 5h)"},
            {"command": "calendar", "description": "Economic calendar (5h)"},
            {"command": "market", "description": "Market open/closed status"},
            {"command": "analyze", "description": "Run full market analysis"},
            {"command": "price", "description": "Current gold price"},
            {"command": "exit", "description": "Close all open positions"},
            {"command": "closeall", "description": "Close all open positions"},
        ]
        
        if not self.enabled:
            log_info("Telegram alerts are disabled (missing keys).")
        else:
            # Register slash-command menu (appears when user taps "/")
            self.register_bot_commands()

    def _send_message(self, text: str, chat_id: str = None) -> None:
        if not self.enabled:
            return

        target_id = chat_id if chat_id is not None else self.personal_chat_id
        if not target_id:
            return

        if text:
            # Sanitize unsupported HTML tags that cause Telegram parse errors
            for br in ["<br>", "<br/>", "<br />", "<BR>", "<BR/>", "<BR />"]:
                text = text.replace(br, "\n")
            text = text.replace("<p>", "").replace("</p>", "\n")
            text = text.replace("<div>", "").replace("</div>", "\n")

        import time as _time
        now = _time.time()

        # Honour the shared backoff window (set by get_updates failures or prior send failures).
        # Queue the message so it isn't silently dropped — we'll flush the queue next time
        # the connection is healthy.
        if now < self._tg_backoff_until:
            if not hasattr(self, "_send_queue"):
                self._send_queue = []
            self._send_queue.append((text, chat_id))
            return

        # Flush any previously queued messages first (FIFO)
        if hasattr(self, "_send_queue") and self._send_queue:
            pending = list(self._send_queue)
            self._send_queue.clear()
            for q_text, q_chat in pending:
                self._send_message(q_text, q_chat)

        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {
            "chat_id": target_id,
            "text": text,
            "parse_mode": "HTML"
        }
        try:
            # 5 s connect + 8 s read — tight enough to not stall the main loop
            response = requests.post(url, json=payload, timeout=(5, 8))
            if response.status_code == 200:
                data = response.json()
                self._tg_fail_count = 0
                self._tg_backoff_until = 0
                if data.get("ok") and target_id == self.personal_chat_id:
                    msg_id = data["result"]["message_id"]
                    self.message_history.append(msg_id)
                    self._cleanup_old_messages(target_id)
            else:
                log_error(f"Telegram API error: {response.text}")
        except Exception:
            # Suppress the full 5-line stack trace — just back off silently
            self._tg_fail_count += 1
            backoff = min(300, 10 * (2 ** min(self._tg_fail_count, 5)))
            self._tg_backoff_until = now + backoff
            log_info(f"[Telegram] Unreachable — backing off {backoff}s (attempt #{self._tg_fail_count})")
            # Re-queue this message so it is delivered when connectivity returns
            if not hasattr(self, "_send_queue"):
                self._send_queue = []
            self._send_queue.append((text, chat_id))

    def _cleanup_old_messages(self, chat_id):
        """Deletes oldest messages if history exceeds max_history."""
        while len(self.message_history) > self.max_history:
            old_msg_id = self.message_history.pop(0)
            try:
                requests.post(self.delete_url, json={"chat_id": chat_id, "message_id": old_msg_id}, timeout=5)
            except: pass

    def send_photo(self, photo_path: str, caption: str = "", chat_id: str = None) -> None:
        if not self.enabled or not os.path.exists(photo_path):
            return
            
        target_id = chat_id if chat_id is not None else self.personal_chat_id
        if not target_id:
            return
            
        url = f"https://api.telegram.org/bot{self.bot_token}/sendPhoto"
        try:
            with open(photo_path, 'rb') as photo:
                payload = {
                    "chat_id": target_id,
                    "caption": caption,
                    "parse_mode": "HTML"
                }
                files = {"photo": photo}
                response = requests.post(url, data=payload, files=files, timeout=20)
                if response.status_code != 200:
                    log_error(f"Telegram photo error: {response.text}")
        except Exception as e:
            log_error(f"Failed to send Telegram photo: {e}")

    def register_bot_commands(self) -> bool:
        """
        Push full command list to Telegram so they appear in the chat menu (/).
        Safe to call multiple times; uses setMyCommands.
        """
        if not self.bot_token or not self.BOT_COMMANDS:
            return False
        url = f"https://api.telegram.org/bot{self.bot_token}/setMyCommands"
        try:
            response = requests.post(
                url,
                json={"commands": self.BOT_COMMANDS},
                timeout=(5, 10),
            )
            if response.status_code == 200 and response.json().get("ok"):
                self._commands_registered = True
                log_info(
                    f"Telegram command menu registered ({len(self.BOT_COMMANDS)} commands)."
                )
                return True
            log_error(f"setMyCommands failed: {response.text}")
            return False
        except Exception as e:
            log_error(f"setMyCommands error: {e}")
            return False

    def help_text(self) -> str:
        """HTML help listing every bot command."""
        lines = [
            "👋 <b>AURUM Gold Bot — Commands</b>",
            "",
            "<b>Account</b>",
            "/balance — Balance &amp; equity",
            "/status — Full account status",
            "/summary — Same as status",
            "/positions — Open positions list",
            "",
            "<b>Market</b>",
            "/levels — S/R zones + next buy/sell + 5h news",
            "/zones · /sr · /briefing — Same as /levels",
            "/news · /calendar — Upcoming news (next 5h)",
            "/market — Open/closed + next open time",
            "/price — Current gold bid/ask",
            "/analyze — Full AI analysis (open market only)",
            "",
            "<b>Trading</b>",
            "/exit · /closeall — Close all open positions",
            "",
            "<b>Help</b>",
            "/start · /help · /menu — This menu",
            "",
            "💬 Or just type a question — AI replies.",
            "⏸ When market is closed: auto AI is off; "
            "questions still get S/R, buy/sell levels &amp; 5h news.",
        ]
        return "\n".join(lines)

    def get_updates(self):
        """Poll Telegram for bot commands. Silently backs off on connectivity issues."""
        if not self.enabled:
            return []

        import time as _time
        now = _time.time()
        # Exponential back-off when Telegram is unreachable (e.g. no internet)
        if now < self._tg_backoff_until:
            return []

        # Retry menu registration if first attempt failed (e.g. offline at boot)
        if not self._commands_registered:
            self.register_bot_commands()

        url = f"https://api.telegram.org/bot{self.bot_token}/getUpdates"
        # Use a SHORT connect timeout so we don't block the main loop.
        # long-poll timeout=0 means "return immediately" — fast enough for a 15-30 s cycle.
        params = {"offset": self.last_update_id + 1, "timeout": 0}
        try:
            response = requests.get(url, params=params, timeout=6)
            if response.status_code == 200:
                data = response.json()
                self._tg_fail_count = 0          # reset on success
                self._tg_backoff_until = 0
                if data["ok"] and data["result"]:
                    updates = data["result"]
                    self.last_update_id = updates[-1]["update_id"]
                    return updates
        except Exception:
            # Silently back off — don't spam the terminal
            self._tg_fail_count += 1
            backoff = min(300, 10 * (2 ** min(self._tg_fail_count, 5)))  # max 5-min pause
            self._tg_backoff_until = now + backoff
        return []

    def send_trade_alert(self, decision: dict, lots: float, entry: float, sl: float, tp1: float, tp2: float) -> None:
        direction = decision.get("decision", "")
        conf = decision.get("confidence", {}).get("score", 0)
        reason = decision.get("reasoning_summary", "N/A")
        
        # 1. strictly formatted signal for the group chat and broadcast channel
        group_msg = (
            f"Signal: {direction} {config.MT5_SYMBOL}\n"
            f"Stop Loss (SL): {sl}\n"
            f"Take Profit (TP): {tp1}\n"
            f"Reason: {reason}\n"
            f"Confidence: {conf}%"
        )
        if self.group_chat_id:
            self._send_message(group_msg, self.group_chat_id)
        if self.broadcast_chat_id:
            self._send_message(group_msg, self.broadcast_chat_id)
            
        # 2. Rich signal for your personal chat
        sl_percent = round(abs(entry - sl) / entry * 100, 2) if entry else 0
        icon = "🚀" if direction == "BUY" else "📉"
        personal_msg = (
            f"🤖 <b>ITZ Adarsh indicator bot</b>\n\n"
            f"{icon} Signal: <b>{direction} {config.MT5_SYMBOL}</b>\n"
            f"📦 Lots: <b>{lots}</b>\n"
            f"📍 Entry: <b>{entry}</b>\n"
            f"🛡️ Stop Loss: <b>{sl} (-{sl_percent}%)</b>\n"
            f"🎯 TP1: <b>{tp1}</b>\n"
            f"🎯 TP2: <b>{tp2}</b>\n"
            f"📊 Confidence: <b>{conf}%</b>\n\n"
            f"📝 Reason: <i>{reason}</i>"
        )
        if self.personal_chat_id:
            self._send_message(personal_msg, self.personal_chat_id)

    def send_hold_alert(self, decision: dict) -> None:
        conf = decision.get("confidence", {}).get("score")
        if conf is None:
            conf = decision.get("smc_score", 0)
            
        min_conf = getattr(config, "TELEGRAM_MIN_CONFIDENCE", 55)
        if conf < min_conf:
            return
            
        reason = decision.get("reasoning_summary", "N/A")
        
        # Strictly formatted message for group/broadcast
        group_msg = (
            f"Signal: HOLD (No Active Trade Setup)\n"
            f"Reason: {reason}\n"
            f"Market Safety Score: {conf}%"
        )
        if self.group_chat_id:
            self._send_message(group_msg, self.group_chat_id)
        if self.broadcast_chat_id:
            self._send_message(group_msg, self.broadcast_chat_id)
            
        # Rich signal for personal chat
        personal_msg = (
            f"🤖 <b>ITZ Adarsh indicator bot</b>\n\n"
            f"⚖️ Signal: <b>HOLD</b>\n"
            f"📊 Confidence/Safety: <b>{conf}%</b>\n\n"
            f"📝 Reason: <i>{reason}</i>"
        )
        if self.personal_chat_id:
            self._send_message(personal_msg, self.personal_chat_id)

    def send_rejected_alert(self, decision: dict, rejection_reason: str) -> None:
        direction = decision.get("decision", "")
        conf = decision.get("confidence", {}).get("score")
        if conf is None:
            conf = decision.get("smc_score", 0)
            
        min_conf = getattr(config, "TELEGRAM_MIN_CONFIDENCE", 55)
        if conf < min_conf:
            return
            
        reason = decision.get("reasoning_summary", "N/A")
        
        # Strictly formatted message for group/broadcast
        group_msg = (
            f"Signal: HOLD (Trade Rejected by Risk Filter)\n"
            f"Reason: AI proposed a {direction} setup but it did not meet safety requirements. {rejection_reason}\n"
            f"Market Safety Score: {conf}%"
        )
        if self.group_chat_id:
            self._send_message(group_msg, self.group_chat_id)
        if self.broadcast_chat_id:
            self._send_message(group_msg, self.broadcast_chat_id)
            
        # Rich signal for personal chat
        personal_msg = (
            f"🤖 <b>ITZ Adarsh indicator bot</b>\n\n"
            f"🛡️ Signal: <b>{direction} (REJECTED)</b>\n"
            f"📊 Confidence/Safety: <b>{conf}%</b>\n"
            f"⚠️ Rejection Reason: <b>{rejection_reason}</b>\n\n"
            f"📝 AI Reasoning: <i>{reason}</i>"
        )
        if self.personal_chat_id:
            self._send_message(personal_msg, self.personal_chat_id)

    def send_trade_closed(self, ticket: int, direction: str, entry: float, exit_price: float, pnl_dollars: float, pnl_percent: float):
        icon = "💰" if pnl_dollars > 0 else "📉"
        msg = (
            f"{icon} <b>TRADE CLOSED</b>\n\n"
            f"🆔 Ticket: <code>{ticket}</code>\n"
            f"↔️ Direction: <b>{direction}</b>\n"
            f"📍 Entry: {entry}\n"
            f"🏁 Exit: {exit_price}\n"
            f"💵 P&L: <b>${round(pnl_dollars, 2)} ({round(pnl_percent, 2)}%)</b>"
        )
        self._send_message(msg, self.personal_chat_id)

    def send_circuit_breaker_alert(self):
        msg = "🛑 <b>CIRCUIT BREAKER ACTIVATED</b>\n\n3 consecutive losses today. Trading paused until tomorrow for safety. 🛡️"
        self._send_message(msg, self.personal_chat_id)

    def send_daily_summary(self, stats_dict: dict):
        pnl = stats_dict.get('pnl', 0)
        trades = stats_dict.get('trades_taken', 0)
        wins = stats_dict.get('wins', 0)
        icon = "🏆" if pnl > 0 else "📊"
        
        msg = (
            f"{icon} <b>DAILY TRADING SUMMARY</b>\n\n"
            f"📈 Total Trades: <b>{trades}</b>\n"
            f"✅ Wins: <b>{wins}</b>\n"
            f"💰 Net P&L: <b>${round(pnl, 2)}</b>"
        )
        self._send_message(msg, self.personal_chat_id)

    def send_error_alert(self, error_message: str):
        msg = f"⚠️ <b>SYSTEM NOTIFICATION</b>\n\nAn error occurred: <code>{error_message}</code>"
        self._send_message(msg, self.personal_chat_id)

    def send_system_start(self):
        # Ensure command menu is live on every start
        self.register_bot_commands()
        self._send_message(
            "⚡ <b>ITZ Adarsh indicator bot ONLINE</b>\n\n"
            "System initialized and scanning markets... 🚀\n\n"
            "Tap <b>Menu</b> or type /help for all commands.",
            self.personal_chat_id,
        )

    def send_system_stop(self):
        self._send_message("🔌 <b>SYSTEM OFFLINE</b>", self.personal_chat_id)

    def send_account_status(self, account_info: dict, todays_trades_count: int):
        balance = account_info.get("balance", 0)
        equity = account_info.get("equity", 0)
        profit = account_info.get("profit", 0)
        free_margin = account_info.get("free_margin", 0)
        
        msg = (
            f"🏦 <b>LIVE ACCOUNT STATUS</b>\n\n"
            f"💵 Balance: <b>${balance:,.2f}</b>\n"
            f"💎 Equity: <b>${equity:,.2f}</b>\n"
            f"📈 Floating: <b>${profit:,.2f}</b>\n"
            f"🛡️ Free Margin: <b>${free_margin:,.2f}</b>\n"
            f"🔄 Today's Trades: <b>{todays_trades_count}</b>"
        )
        self._send_message(msg, self.personal_chat_id)

    def send_thinking(self, decision: str, confidence: int, reasoning: str):
        min_conf = getattr(config, "TELEGRAM_MIN_CONFIDENCE", 55)
        if confidence < min_conf:
            return
            
        icon = "⚖️" if decision == "HOLD" else "🔥"
        msg = (
            f"{icon} <b>AI ANALYSIS ENGINE</b>\n\n"
            f"Decision: <b>{decision}</b>\n"
            f"Confidence: <b>{confidence}%</b>\n\n"
            f"🧐 Logic: <i>{reasoning}</i>"
        )
        self._send_message(msg, self.personal_chat_id)

    def send_status(self, message: str):
        msg = f"ℹ️ <b>BOT NOTIFICATION</b>\n\n{message}"
        self._send_message(msg, self.personal_chat_id)

    def send_position_update(self, pos: dict, duration_seconds: int):
        ticket = pos.get("ticket")
        profit = pos.get("profit", 0)
        pips = pos.get("pips", 0)
        direction = pos.get("direction")
        
        icon = "⏳"
        msg = (
            f"{icon} <b>POSITION MONITOR: {duration_seconds}s ELAPSED</b>\n\n"
            f"🆔 Ticket: <code>{ticket}</code>\n"
            f"↔️ Direction: <b>{direction}</b>\n"
            f"💰 Current Profit: <b>${profit:,.2f}</b>\n"
            f"📈 Points/Pips: <b>{pips:.1f}</b>\n\n"
            f"✅ <i>Trade is now in active management phase. Trailing stop and Break-even filters are now live.</i>"
        )
        self._send_message(msg, self.personal_chat_id)

    # ── NEWS TRADING ALERTS ─────────────────────────────────────────────────

    def send_news_pre_alert(self, html_message: str) -> None:
        """T-5 (or generic) news intelligence alert to personal + optional broadcast."""
        if not html_message:
            return
        if self.personal_chat_id:
            self._send_message(html_message, self.personal_chat_id)
        if self.broadcast_chat_id:
            self._send_message(html_message, self.broadcast_chat_id)

    def send_news_trade_opened(self, data: dict) -> None:
        """After placing a red-folder news trade."""
        direction = data.get("direction", "")
        icon = "🚀" if direction == "BUY" else "📉"
        msg = (
            f"{icon} <b>NEWS TRADE PLACED</b> (T-1m red folder)\n\n"
            f"📰 Event: <b>{data.get('event_name', 'N/A')}</b>\n"
            f"📈 Gold Bias: <b>{data.get('bias', 'N/A')}</b>\n"
            f"↔️ Direction: <b>{direction} {data.get('symbol', config.MT5_SYMBOL)}</b>\n"
            f"🆔 Ticket: <code>{data.get('ticket')}</code>\n"
            f"📦 Lots: <b>{data.get('lots')}</b>\n"
            f"📍 Entry: <b>{data.get('entry')}</b>\n"
            f"🛡️ SL: <b>{data.get('sl')}</b>\n"
            f"🎯 TP: <b>{data.get('tp')}</b>\n"
            f"⏱ Mins to release: <b>{data.get('minutes_to_news', 1)}</b>\n"
            f"💰 Expected target: <i>{data.get('expected_target', '')}</i>\n\n"
            f"🧠 Reasoning:\n<i>{data.get('reasoning', '')}</i>"
        )
        if self.personal_chat_id:
            self._send_message(msg, self.personal_chat_id)
        if self.group_chat_id:
            self._send_message(
                f"Signal: {direction} {data.get('symbol', config.MT5_SYMBOL)} (NEWS)\n"
                f"Stop Loss (SL): {data.get('sl')}\n"
                f"Take Profit (TP): {data.get('tp')}\n"
                f"Reason: RED FOLDER — {data.get('event_name')}\n"
                f"Bias: {data.get('bias')}",
                self.group_chat_id,
            )
        if self.broadcast_chat_id:
            self._send_message(msg, self.broadcast_chat_id)

    def send_news_trade_closed(self, data: dict) -> None:
        """After a news trade is closed (TP/SL/manual)."""
        pnl = float(data.get("pnl") or 0)
        icon = "💰" if pnl >= 0 else "📉"
        msg = (
            f"{icon} <b>NEWS TRADE CLOSED</b>\n\n"
            f"📰 Event: <b>{data.get('event_name', 'N/A')}</b>\n"
            f"🆔 Ticket: <code>{data.get('ticket')}</code>\n"
            f"↔️ Direction: <b>{data.get('direction')}</b>\n"
            f"📍 Entry: {data.get('entry')}\n"
            f"🏁 Exit: {data.get('exit')}\n"
            f"📦 Lots: {data.get('lots')}\n"
            f"💵 P&amp;L: <b>${pnl:,.2f}</b>\n"
            f"📈 Bias was: {data.get('bias', 'N/A')}\n"
            f"🎯 Target note: <i>{data.get('expected_target', '')}</i>"
        )
        if self.personal_chat_id:
            self._send_message(msg, self.personal_chat_id)
        if self.broadcast_chat_id:
            self._send_message(msg, self.broadcast_chat_id)
