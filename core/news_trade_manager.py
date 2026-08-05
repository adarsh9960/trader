"""
News Trade Manager
==================
World Monitor–aligned red-folder news automation:

1. **T-5 min** — Telegram pre-alert for ALL upcoming HIGH/MEDIUM events with
   gold bias, full reasoning, details, and expected gold target.
2. **T-1 min** — Market entry on ALL red-folder (HIGH impact) events.
3. **After place** — Telegram confirmation of the news trade.
4. **After close** — Telegram summary of the news trade P&L.

Runs on its own high-frequency poll thread so 60–240s analysis cycles never
miss the entry window.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Optional

import config
from core.session_manager import SessionManager
from utils.logger import log_error, log_info, log_success, log_warning


class NewsTradeManager:
    def __init__(
        self,
        news_fetcher,
        mt5,
        trade_executor,
        telegram,
        indicator_engine,
        groq_brain=None,
    ):
        self.news_fetcher = news_fetcher
        self.mt5 = mt5
        self.trade_executor = trade_executor
        self.telegram = telegram
        self.indicator_engine = indicator_engine
        self.groq_brain = groq_brain
        self.session = SessionManager()

        self.is_running = False
        self._thread: Optional[threading.Thread] = None
        self._last_closed_notify = 0.0

        # De-dupe sets (persist for process lifetime)
        self._t5_alerted: set[str] = set()
        self._t1_entered: set[str] = set()
        # ticket -> event meta for close notifications
        self._active_news_trades: dict[int, dict] = {}
        self._closed_notified: set[int] = set()
        self._lock = threading.Lock()

    # ── lifecycle ──────────────────────────────────────────────────────────

    def start(self):
        if not getattr(config, "NEWS_TRADE_ENABLED", True):
            log_info("NewsTradeManager disabled (NEWS_TRADE_ENABLED=False).")
            return
        if self._thread and self._thread.is_alive():
            return
        self.is_running = True
        self._thread = threading.Thread(
            target=self._loop, daemon=True, name="NewsTradeManager"
        )
        self._thread.start()
        log_success(
            f"📰 NewsTradeManager started — "
            f"T-{getattr(config, 'NEWS_ALERT_LEAD_MINUTES', 5)}m Telegram alerts, "
            f"T-{getattr(config, 'NEWS_TRADE_LEAD_MINUTES', 1)}m red-folder entries "
            f"(poll {getattr(config, 'NEWS_TRADE_POLL_SECONDS', 15)}s)."
        )

    def stop(self):
        self.is_running = False

    def _wait_for_market_open(self):
        """Block news trading until market opens. Logs periodically."""
        status = self.session.market_status()
        sec = int(status["seconds_to_open"])
        nxt = status["next_open_utc"]
        log_warning(
            f"⏸ News engine: market CLOSED until {nxt} "
            f"({sec // 3600}h {(sec % 3600) // 60}m)."
        )
        now = time.time()
        if now - self._last_closed_notify > 3600:
            self._last_closed_notify = now
            try:
                self.telegram._send_message(
                    f"⏸ <b>MARKET CLOSED</b>\n"
                    f"News trades paused.\n"
                    f"Opens: <b>{nxt}</b>\n"
                    f"Wait: ~{sec // 3600}h {(sec % 3600) // 60}m"
                )
            except Exception:
                pass

        while self.is_running and not self.session.is_market_open():
            left = self.session.seconds_until_market_open()
            chunk = 30 if left <= 600 else 60
            chunk = min(chunk, max(5, left if left > 0 else 5))
            for _ in range(chunk):
                if not self.is_running or self.session.is_market_open():
                    break
                time.sleep(1)

    def _loop(self):
        poll = max(5, int(getattr(config, "NEWS_TRADE_POLL_SECONDS", 15)))
        # Initial brief delay so MT5 + news cache warm up
        time.sleep(5)
        while self.is_running:
            try:
                # Market closed → wait until open, then resume news analysis
                if not self.session.is_market_open():
                    self._wait_for_market_open()
                    if not self.is_running:
                        return
                    log_success("🟢 Market OPEN — news engine resumed.")
                    time.sleep(2)

                self.tick()
            except Exception as e:
                log_error(f"NewsTradeManager tick error: {e}")
            for _ in range(poll):
                if not self.is_running:
                    return
                if not self.session.is_market_open():
                    break
                time.sleep(1)

    # ── main tick ──────────────────────────────────────────────────────────

    def tick(self):
        # Hard gate: never schedule news entries while market is closed
        if not self.session.is_market_open():
            return

        alert_lead = float(getattr(config, "NEWS_ALERT_LEAD_MINUTES", 5))
        entry_lead = float(getattr(config, "NEWS_TRADE_LEAD_MINUTES", 1))
        window = float(getattr(config, "NEWS_TRADE_WINDOW_SEC", 45))
        alert_impacts = tuple(getattr(config, "NEWS_ALERT_IMPACTS", ("HIGH", "MEDIUM")))
        trade_impact = str(getattr(config, "NEWS_TRADE_MIN_IMPACT", "HIGH")).upper()

        # Force fresh minutes_from_now on cached events
        # (filter recomputes minutes each call if we bust nothing — use get_upcoming)
        upcoming = self.news_fetcher.get_upcoming_events(hours_ahead=12)

        # 1) T-5 alerts for all upcoming HIGH/MEDIUM (future only)
        t5_events = []
        t1_events = []
        for e in upcoming:
            if e.get("is_past"):
                continue
            impact = str(e.get("impact", "")).upper()
            mins = e.get("minutes_from_now")
            if mins is None:
                continue
            sec_to = mins * 60.0

            if impact in {str(i).upper() for i in alert_impacts}:
                if abs(sec_to - alert_lead * 60.0) <= window:
                    t5_events.append(e)

            if impact == trade_impact:
                if abs(sec_to - entry_lead * 60.0) <= window:
                    t1_events.append(e)

        for e in t5_events:
            self._handle_t5_alert(e)

        for e in t1_events:
            self._handle_t1_entry(e)

        # 2) Watch news trade closes
        self._watch_news_trade_closes()

    # ── T-5 Telegram ───────────────────────────────────────────────────────

    def _handle_t5_alert(self, event: dict):
        key = self.news_fetcher.event_key(event)
        with self._lock:
            if key in self._t5_alerted:
                return
            self._t5_alerted.add(key)

        if "pre_release_trade_direction" not in event:
            event.update(self.news_fetcher.compute_event_gold_bias(event))

        # Enrich with AI when available
        ai_extra = ""
        if self.groq_brain:
            try:
                ai_extra = self.groq_brain.analyze_upcoming_news_event(event) or ""
            except Exception as e:
                log_warning(f"AI news event analysis failed: {e}")

        # Optional WorldMonitor gold snapshot
        wm_note = ""
        try:
            ctx = {}
            if hasattr(self.news_fetcher, "_wm") and self.news_fetcher._wm:
                gold = self.news_fetcher._wm.summarize_gold_intelligence()
                if gold.get("available"):
                    wm_note = (
                        f"WorldMonitor gold bias: {gold.get('gold_bias')} "
                        f"({'; '.join((gold.get('reasons') or [])[:2])})"
                    )
        except Exception:
            pass

        mins = event.get("minutes_from_now", getattr(config, "NEWS_ALERT_LEAD_MINUTES", 5))
        impact = str(event.get("impact", "")).upper()
        red = "🔴 RED FOLDER" if impact == "HIGH" else "🟠 MEDIUM"
        direction = event.get("pre_release_trade_direction", "HOLD")
        bias = event.get("pre_release_gold_bias", "NEUTRAL")
        will_trade = (
            impact == str(getattr(config, "NEWS_TRADE_MIN_IMPACT", "HIGH")).upper()
            and direction in ("BUY", "SELL")
        )

        plan = (
            f"Entry planned in ~{getattr(config, 'NEWS_TRADE_LEAD_MINUTES', 1)} min "
            f"→ <b>{direction}</b> gold"
            if will_trade
            else (
                "Red folder but no clear pre-bias (HOLD) — monitor only"
                if impact == "HIGH"
                else "Alert only (medium impact — no auto entry)"
            )
        )

        msg = (
            f"⏰ <b>NEWS DROP IN ~{int(round(mins))} MIN</b>\n"
            f"{red}\n\n"
            f"📰 <b>{self._esc(event.get('event_name', 'Event'))}</b>\n"
            f"💱 Currency: <b>{event.get('currency', '?')}</b>\n"
            f"🕒 Release (UTC): <code>{self._esc(str(event.get('time_utc', '')))}</code>\n"
            f"📊 Forecast: <b>{self._esc(str(event.get('forecast', 'N/A')))}</b> | "
            f"Previous: <b>{self._esc(str(event.get('previous', 'N/A')))}</b>\n"
            f"🏷️ Type: {event.get('event_type', 'MACRO')} | "
            f"Source: {event.get('source', 'calendar')}\n\n"
            f"📈 <b>Gold Bias: {bias}</b>\n"
            f"🎯 Direction plan: <b>{direction}</b>\n"
            f"💰 Expected target: <i>{self._esc(event.get('expected_target_note', ''))}</i>\n"
            f"📏 Expected move: ~{event.get('expected_gold_move_pts', '?')} pts\n\n"
            f"🧠 <b>Reasoning</b>\n"
            f"<i>{self._esc(event.get('pre_release_reasoning', ''))}</i>\n"
        )
        if ai_extra:
            msg += f"\n🤖 <b>AI Detail</b>\n<i>{self._esc(ai_extra[:900])}</i>\n"
        if wm_note:
            msg += f"\n🌐 {self._esc(wm_note)}\n"
        msg += f"\n⚡ <b>Action:</b> {plan}"

        try:
            self.telegram.send_news_pre_alert(msg)
            log_success(f"T-5 news alert sent: {event.get('event_name')}")
        except Exception as e:
            log_error(f"Failed to send T-5 news alert: {e}")

    # ── T-1 red folder entry ───────────────────────────────────────────────

    def _handle_t1_entry(self, event: dict):
        key = self.news_fetcher.event_key(event)
        with self._lock:
            if key in self._t1_entered:
                return
            # Reserve immediately to avoid double-fire on slow order path
            self._t1_entered.add(key)

        if "pre_release_trade_direction" not in event:
            event.update(self.news_fetcher.compute_event_gold_bias(event))

        direction = event.get("pre_release_trade_direction", "HOLD")
        if direction not in ("BUY", "SELL"):
            log_info(
                f"Red folder {event.get('event_name')}: no directional bias "
                f"({direction}) — skipping auto entry."
            )
            try:
                self.telegram.send_news_pre_alert(
                    f"🔴 <b>RED FOLDER — 1 MIN TO DROP</b>\n\n"
                    f"📰 {self._esc(event.get('event_name', ''))}\n"
                    f"No clear pre-release edge → <b>NO TRADE</b>\n"
                    f"<i>{self._esc(event.get('pre_release_reasoning', ''))}</i>"
                )
            except Exception:
                pass
            return

        symbol = config.MT5_SYMBOL
        account = self.mt5.get_account_info()
        if not account:
            log_error("News trade aborted: no account info")
            with self._lock:
                self._t1_entered.discard(key)
            return

        tick = self.mt5.get_current_price(symbol)
        if not tick:
            log_error("News trade aborted: no tick")
            with self._lock:
                self._t1_entered.discard(key)
            return

        price_data = self.mt5.get_all_timeframe_data(symbol) or {}
        indicators = self.indicator_engine.calculate_all(
            price_data.get("m1"), price_data.get("m5"), price_data.get("m10"),
            price_data.get("m15"), price_data.get("m30"), price_data.get("h1"),
            price_data.get("h4"), price_data.get("daily"), symbol=symbol
        ) if price_data else {}

        atr = float(
            indicators.get("atr_14_m5")
            or indicators.get("atr_14_h1")
            or 3.0
        )
        entry = tick["ask"] if direction == "BUY" else tick["bid"]
        sl_mult = float(getattr(config, "NEWS_TRADE_SL_ATR_MULT", 1.8))
        rr = float(getattr(config, "NEWS_TRADE_RR", 2.0))
        sl_dist = max(atr * sl_mult, 2.0)
        tp_dist = sl_dist * rr

        if direction == "BUY":
            sl = entry - sl_dist
            tp = entry + tp_dist
        else:
            sl = entry + sl_dist
            tp = entry - tp_dist

        expected_move = float(event.get("expected_gold_move_pts") or tp_dist)
        # Prefer expected news move for TP when larger than RR target
        if expected_move > tp_dist:
            tp = entry + expected_move if direction == "BUY" else entry - expected_move

        decision = {
            "decision": direction,
            "is_news_trade": True,
            "news_event": event.get("event_name"),
            "reasoning_summary": event.get("pre_release_reasoning", "Red folder news entry"),
            "confidence": {
                "score": 85,
                "primary_reasons": [
                    f"RED FOLDER T-1m: {event.get('event_name')}",
                    f"Gold bias: {event.get('pre_release_gold_bias')}",
                    event.get("expected_target_note", ""),
                ],
            },
            "trade_details": {
                "order_type": "MARKET",
                "entry": entry,
                "sl": sl,
                "tp1": tp,
                "tp2": tp,
                "is_news_trade": True,
                "news_event": event.get("event_name"),
            },
        }

        log_info(
            f"🔴 Placing red-folder news trade: {direction} {symbol} "
            f"for {event.get('event_name')} (T-1m)"
        )
        res = self.trade_executor.execute_trade(
            decision, account, atr, symbol=symbol, indicators=indicators,
            force_news_trade=True,
        )

        if res.get("success"):
            ticket = res.get("ticket")
            lots = res.get("lots") or 0
            fill = res.get("entry_price") or res.get("execution_price") or entry
            with self._lock:
                if ticket:
                    self._active_news_trades[int(ticket)] = {
                        "event_name": event.get("event_name"),
                        "direction": direction,
                        "entry": fill,
                        "sl": sl,
                        "tp": tp,
                        "lots": lots,
                        "bias": event.get("pre_release_gold_bias"),
                        "reasoning": event.get("pre_release_reasoning"),
                        "expected_target": event.get("expected_target_note"),
                        "time_utc": event.get("time_utc"),
                        "opened_at": datetime.now(timezone.utc).isoformat(),
                    }
            try:
                self.telegram.send_news_trade_opened({
                    "ticket": ticket,
                    "direction": direction,
                    "symbol": symbol,
                    "lots": lots,
                    "entry": fill,
                    "sl": sl,
                    "tp": tp,
                    "event_name": event.get("event_name"),
                    "bias": event.get("pre_release_gold_bias"),
                    "reasoning": event.get("pre_release_reasoning"),
                    "expected_target": event.get("expected_target_note"),
                    "minutes_to_news": event.get("minutes_from_now"),
                })
            except Exception as e:
                log_error(f"News open Telegram failed: {e}")
            log_success(f"News trade opened ticket={ticket} {direction}")
        else:
            err = res.get("error", "unknown")
            log_error(f"News trade failed: {err}")
            try:
                self.telegram.send_news_pre_alert(
                    f"🔴 <b>RED FOLDER ENTRY FAILED</b>\n\n"
                    f"📰 {self._esc(event.get('event_name', ''))}\n"
                    f"Planned: <b>{direction}</b>\n"
                    f"Error: <code>{self._esc(str(err))}</code>"
                )
            except Exception:
                pass
            # Allow retry on next poll if still in window
            with self._lock:
                self._t1_entered.discard(key)

    # ── close watch ────────────────────────────────────────────────────────

    def _watch_news_trade_closes(self):
        with self._lock:
            active = dict(self._active_news_trades)
        if not active:
            return

        symbol = config.MT5_SYMBOL
        open_positions = self.mt5.get_open_positions(symbol, only_bot_trades=False) or []
        open_tickets = {int(p["ticket"]) for p in open_positions}

        for ticket, meta in list(active.items()):
            if ticket in open_tickets:
                continue
            if ticket in self._closed_notified:
                continue

            # Position gone → closed by TP/SL/manual
            pnl, exit_price = self._resolve_close_stats(ticket, meta)
            self._closed_notified.add(ticket)
            with self._lock:
                self._active_news_trades.pop(ticket, None)

            try:
                self.telegram.send_news_trade_closed({
                    "ticket": ticket,
                    "direction": meta.get("direction"),
                    "symbol": symbol,
                    "entry": meta.get("entry"),
                    "exit": exit_price,
                    "lots": meta.get("lots"),
                    "pnl": pnl,
                    "event_name": meta.get("event_name"),
                    "bias": meta.get("bias"),
                    "expected_target": meta.get("expected_target"),
                })
                log_success(f"News trade close alert sent ticket={ticket} pnl={pnl}")
            except Exception as e:
                log_error(f"News close Telegram failed: {e}")

    def _resolve_close_stats(self, ticket: int, meta: dict):
        pnl = 0.0
        exit_price = meta.get("entry")
        try:
            import MetaTrader5 as mt5
            time.sleep(0.3)
            deals = mt5.history_deals_get(ticket=ticket)
            if deals:
                # Sum profit on deals for this position
                pnl = sum(float(d.profit) + float(getattr(d, "swap", 0) or 0)
                          + float(getattr(d, "commission", 0) or 0) for d in deals
                          if int(getattr(d, "position_id", 0) or 0) == ticket
                          or int(getattr(d, "order", 0) or 0) == ticket
                          or True)
                # Prefer last deal price as exit
                exit_price = deals[-1].price
                # More accurate: only exit deals (entry+exit both in history)
                profits = [float(d.profit) for d in deals if float(d.profit) != 0]
                if profits:
                    pnl = sum(float(d.profit) + float(getattr(d, "swap", 0) or 0)
                              + float(getattr(d, "commission", 0) or 0) for d in deals)
        except Exception as e:
            log_warning(f"Could not resolve close stats for {ticket}: {e}")
        return pnl, exit_price

    @staticmethod
    def _esc(text: str) -> str:
        if text is None:
            return ""
        return (
            str(text)
            .replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
        )
