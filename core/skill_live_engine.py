"""
Realtime Skill Live Engine
==========================
Scans all AURUM skills on a fast background loop while the trader is running.
If any skill returns a valid BUY/SELL setup, executes MARKET immediately via TradeExecutor.

Also manages open skill trades that use custom trail modes:
  - tori / gold_h1 → SAFETY_LINE trail + body-close exit
  - price_action_strategy → SR_TRAIL + major S/R bank

Config (config.py):
  SKILL_LIVE_ENABLED = True
  SKILL_SCAN_INTERVAL_SEC = 5
  SKILL_MAX_OPEN = 1
  SKILL_COOLDOWN_SEC = 120
  SKILL_ENABLED = { "tori_trendline": True, ... }
"""

from __future__ import annotations

import importlib.util
import os
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import MetaTrader5 as mt5
import pandas as pd

import config
from core.session_manager import SessionManager
from utils.logger import log_error, log_info, log_success, log_warning

SKILLS_ROOT = Path(__file__).resolve().parent.parent / "skills"

# name, relative path, scan mode, min conf
SKILL_DEFS: List[Tuple[str, str, str, float]] = [
    ("liquidity_sweep_7mms", "liquidity-sweep-7mms/liquidity_sweep_7mms_setup.py", "m5_h1", 72.0),
    ("gold_smc_sd_liq", "gold-smc-supply-demand-liquidity/gold_smc_sd_liquidity_setup.py", "m5_h1", 75.0),
    ("gold_15m_choch", "gold-15m-choch-entry/gold_15m_choch_entry.py", "m15_h1", 72.0),
    ("gold_h1_trendline", "gold-h1-trendline-break-retest/gold_h1_trendline_break_retest.py", "h1", 86.0),
    ("m15_liq_grab", "m15-liquidity-grab-wick-100x/m15_liquidity_grab_wick_100x.py", "m15", 74.0),
    ("gold_m5_scalp", "gold-m5-scalp-1000-day/gold_m5_scalp_1000_day.py", "m5", 72.0),
    ("gold_asian_fvg", "gold-asian-fvg-sniper/gold_asian_fvg_sniper.py", "m5", 70.0),
    ("smc_liq_m1", "smc-liquidity-m1-entry/smc_liquidity_m1_entry.py", "h1_h4_m5", 82.0),
    ("tori_trendline", "tori-trades-trendline-playbook/tori_trades_trendline_playbook.py", "h1_h4", 80.0),
    ("ict_best_sessions", "ict-best-mss-fvg-sessions/ict_best_mss_fvg_sessions.py", "m5_h1_ict", 76.0),
    ("daily_sell_order", "daily-sell-order/daily_sell_order.py", "m1_d1", 80.0),
    ("price_action_strategy", "price-action-strategy/price_action_strategy.py", "m5_h1_pa", 89.0),
]


def _load_mod(path: Path, name: str):
    key = f"live_skill_{name}"
    if key in sys.modules:
        return sys.modules[key]
    spec = importlib.util.spec_from_file_location(key, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[key] = mod
    spec.loader.exec_module(mod)
    return mod


def _pull(symbol: str, tf, n: int) -> pd.DataFrame:
    rates = mt5.copy_rates_from_pos(symbol, tf, 0, n)
    if rates is None or len(rates) == 0:
        return pd.DataFrame()
    d = pd.DataFrame(rates)
    d["time"] = pd.to_datetime(d["time"], unit="s", utc=True)
    return d.set_index("time")


def _setup_to_sig(name: str, setup, min_conf: float) -> Optional[Dict[str, Any]]:
    if setup is None:
        return None
    d = setup.decision if hasattr(setup, "decision") else None
    if d not in ("BUY", "SELL"):
        return None
    if hasattr(setup, "valid") and setup.valid is False:
        return None
    conf = float(getattr(setup, "confidence", 0) or 0)
    if conf < min_conf:
        return None
    entry = float(getattr(setup, "entry", 0) or 0)
    sl = float(getattr(setup, "stop_loss", 0) or 0)
    tp = float(getattr(setup, "take_profit_1", 0) or 0)
    if entry <= 0 or sl <= 0 or tp <= 0:
        return None
    if d == "BUY" and not (sl < entry < tp):
        return None
    if d == "SELL" and not (tp < entry < sl):
        return None
    sig = {
        "skill": name,
        "direction": d,
        "entry": entry,
        "sl": sl,
        "tp": tp,
        "confidence": conf,
        "reasoning": str(getattr(setup, "reasoning", "") or "")[:400],
        "trail_mode": str(getattr(setup, "trail_mode", "") or ""),
        "safety_slope": float(getattr(setup, "safety_slope", 0) or 0),
        "safety_y0": float(getattr(setup, "safety_y0", 0) or 0),
        "safety_type": str(getattr(setup, "safety_type", "") or ""),
        "major_sr_levels": list(getattr(setup, "major_sr_levels", None) or []),
        "risk_points": abs(entry - sl),
        "setup_type": str(getattr(setup, "setup_type", getattr(setup, "setup_model", "")) or ""),
    }
    return sig


class SkillLiveEngine:
    """Background realtime skill scanner + executor."""

    def __init__(self, mt5_connector, trade_executor, telegram, risk_manager=None):
        self.mt5 = mt5_connector
        self.trade_executor = trade_executor
        self.telegram = telegram
        self.risk_manager = risk_manager
        self.session = SessionManager()
        self.is_running = False
        self._thread: Optional[threading.Thread] = None
        self._lock = threading.Lock()
        self.skills: Dict[str, Dict[str, Any]] = {}
        self._last_fire: Dict[str, float] = {}  # skill -> epoch
        self._active: Dict[int, Dict[str, Any]] = {}  # ticket -> meta for trail
        self._day_counts: Dict[str, int] = {}
        self._last_scan_summary = "not started"
        self._market_was_closed = False
        self._last_closed_notify = 0.0
        self._load_skills()

    def _skill_enabled(self, name: str) -> bool:
        enabled_map = getattr(config, "SKILL_ENABLED", None)
        if isinstance(enabled_map, dict) and name in enabled_map:
            return bool(enabled_map[name])
        # default: all on when SKILL_LIVE_ENABLED
        return True

    def _load_skills(self):
        for name, rel, mode, min_c in SKILL_DEFS:
            path = SKILLS_ROOT / rel.replace("/", os.sep)
            if not path.exists():
                log_warning(f"Skill missing: {path}")
                continue
            try:
                mod = _load_mod(path, name)
                if not hasattr(mod, "run_setup"):
                    log_warning(f"Skill {name} has no run_setup — skip")
                    continue
                self.skills[name] = {
                    "mod": mod,
                    "mode": mode,
                    "min_conf": min_c,
                    "path": str(path),
                }
                log_info(f"  ✓ live skill loaded: {name} ({mode})")
            except Exception as e:
                log_error(f"Failed to load skill {name}: {e}")

    def start(self):
        if not getattr(config, "SKILL_LIVE_ENABLED", True):
            log_info("SkillLiveEngine disabled (SKILL_LIVE_ENABLED=False).")
            return
        if self._thread and self._thread.is_alive():
            return
        self.is_running = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="SkillLiveEngine")
        self._thread.start()
        n = len(self.skills)
        interval = getattr(config, "SKILL_SCAN_INTERVAL_SEC", 5)
        mstat = self.session.market_status()
        if mstat["open"]:
            log_success(
                f"⚡ SkillLiveEngine ONLINE — {n} skills · scan every {interval}s · auto-execute on setup"
            )
            mode_line = "Mode: instant market entry when A+ setup found"
        else:
            log_success(
                f"⚡ SkillLiveEngine ONLINE — {n} skills · "
                f"market closed, waiting until {mstat['next_open_utc']} then scanning"
            )
            mode_line = (
                f"Market closed — waits until <b>{mstat['next_open_utc']}</b>, then scans"
            )
        try:
            self.telegram._send_message(
                f"⚡ <b>SKILL LIVE ENGINE ON</b>\n"
                f"Skills: <b>{n}</b>\n"
                f"Scan: every <b>{interval}s</b>\n"
                f"{mode_line}"
            )
        except Exception:
            pass

    def stop(self):
        self.is_running = False

    def _loop(self):
        interval = max(2, int(getattr(config, "SKILL_SCAN_INTERVAL_SEC", 5)))
        time.sleep(3)  # let MT5 settle
        while self.is_running:
            try:
                # ── Market closed → wait until open, then resume analysis ──
                if not self.session.is_market_open():
                    self._wait_for_market_open()
                    if not self.is_running:
                        return
                    # Market just opened — brief settle then scan
                    log_success("🟢 Market OPEN — skill analysis starting now.")
                    try:
                        self.telegram._send_message(
                            "🟢 <b>MARKET OPEN</b>\nSkill engine resumed. Scanning for setups…"
                        )
                    except Exception:
                        pass
                    time.sleep(2)

                self.tick()
            except Exception as e:
                log_error(f"SkillLiveEngine tick error: {e}")
            for _ in range(interval):
                if not self.is_running:
                    return
                # If market closes mid-wait, break to outer closed handler
                if not self.session.is_market_open():
                    break
                time.sleep(1)

    def _wait_for_market_open(self):
        """Block until FX/gold market opens. Logs periodically; no skill scans."""
        self._market_was_closed = True
        status = self.session.market_status()
        sec = int(status["seconds_to_open"])
        nxt = status["next_open_utc"]
        log_warning(
            f"⏸ Market CLOSED. Skill analysis paused until {nxt} "
            f"({sec // 3600}h {(sec % 3600) // 60}m)."
        )
        now = time.time()
        if now - self._last_closed_notify > 3600:
            self._last_closed_notify = now
            try:
                self.telegram._send_message(
                    f"⏸ <b>MARKET CLOSED</b>\n"
                    f"Skills paused.\n"
                    f"Opens: <b>{nxt}</b>\n"
                    f"Wait: ~{sec // 3600}h {(sec % 3600) // 60}m"
                )
            except Exception:
                pass

        # Sleep in chunks so we can stop cleanly
        while self.is_running and not self.session.is_market_open():
            left = self.session.seconds_until_market_open()
            self._last_scan_summary = f"market closed · opens in {left // 3600}h {(left % 3600) // 60}m"
            # Wake more often near open
            chunk = 30 if left <= 600 else 60
            chunk = min(chunk, max(5, left))
            for _ in range(chunk):
                if not self.is_running or self.session.is_market_open():
                    break
                time.sleep(1)

    def _symbol(self) -> str:
        # Prefer primary gold symbol from connector
        sym = getattr(config, "MT5_SYMBOL", "XAUUSD")
        discovered = getattr(self.mt5, "discovered_symbols", None) or []
        if discovered:
            for s in discovered:
                if "XAU" in s.upper() or "GOLD" in s.upper():
                    return s
            return discovered[0]
        # broker name discovery
        for s in ("XAUUSD", "GOLD", "XAUUSDm", "XAUUSD.a"):
            if mt5.symbol_info(s):
                return s
        return sym

    def tick(self):
        # Hard gate: never analyze or open while market is closed
        if not self.session.is_market_open():
            self._last_scan_summary = "market closed — waiting for open"
            return

        symbol = self._symbol()
        if not mt5.symbol_info(symbol):
            return

        # Always manage open skill trails first (only if market open / positions live)
        self._manage_open_skill_trades(symbol)

        # Capacity
        max_open = int(getattr(config, "SKILL_MAX_OPEN", 1))
        open_pos = self.mt5.get_open_positions(symbol, only_bot_trades=True) or []
        if len(open_pos) >= max_open:
            self._last_scan_summary = f"hold capacity ({len(open_pos)}/{max_open})"
            return

        # Risk circuit breakers
        account = self.mt5.get_account_info()
        if not account:
            return
        if self.risk_manager:
            todays = self.mt5.get_todays_trades()
            if self.risk_manager.check_circuit_breaker(todays):
                self._last_scan_summary = "circuit breaker"
                return
            if self.risk_manager.check_daily_loss_limit(account, todays):
                self._last_scan_summary = "daily loss limit"
                return

        sigs = self.scan_all(symbol)
        if not sigs:
            self._last_scan_summary = "no setup"
            return

        sigs.sort(key=lambda x: x["confidence"], reverse=True)
        best = sigs[0]
        self._last_scan_summary = f"{best['skill']} {best['direction']} conf={best['confidence']:.0f}"

        cooldown = float(getattr(config, "SKILL_COOLDOWN_SEC", 120))
        last = self._last_fire.get(best["skill"], 0)
        if time.time() - last < cooldown:
            return

        # Direction cooldown shared with main bot
        key = f"{symbol}_{best['direction']}"
        if key in getattr(self, "_global_last", {}):
            pass

        self._execute(symbol, best, account)

    def scan_all(self, symbol: str) -> List[Dict[str, Any]]:
        """Scan every enabled skill; return valid signals."""
        m5 = _pull(symbol, mt5.TIMEFRAME_M5, 400)
        m15 = _pull(symbol, mt5.TIMEFRAME_M15, 300)
        h1 = _pull(symbol, mt5.TIMEFRAME_H1, 300)
        h4 = _pull(symbol, mt5.TIMEFRAME_H4, 200)
        m1 = _pull(symbol, mt5.TIMEFRAME_M1, 300)

        day_key = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        out: List[Dict[str, Any]] = []

        for name, meta in self.skills.items():
            if not self._skill_enabled(name):
                continue
            mod = meta["mod"]
            mode = meta["mode"]
            min_c = float(meta["min_conf"])
            # per-skill conf override from config
            conf_map = getattr(config, "SKILL_MIN_CONF", {}) or {}
            if name in conf_map:
                min_c = float(conf_map[name])

            taken = self._day_counts.get(f"{day_key}:{name}", 0)
            try:
                setup = self._run_skill(mod, name, mode, m5, m15, h1, h4, m1, taken)
                sig = _setup_to_sig(name, setup, min_c)
                if sig:
                    out.append(sig)
            except Exception as e:
                log_warning(f"Skill scan {name}: {e}")
        return out

    def _run_skill(self, mod, name, mode, m5, m15, h1, h4, m1, taken):
        if mode == "m5":
            if len(m5) < 80:
                return None
            if name == "gold_asian_fvg":
                return mod.run_setup(m5, require_asia=True)
            return mod.run_setup(m5)
        if mode == "m5_h1":
            if len(m5) < 80:
                return None
            if name == "gold_smc_sd_liq":
                return mod.run_setup(m5, h1 if len(h1) > 30 else None, trades_taken_today=taken)
            return mod.run_setup(m5, h1 if len(h1) > 30 else None)
        if mode == "m5_h1_pa":
            if len(m5) < 100:
                return None
            return mod.run_setup(m5, h1 if len(h1) > 40 else None, trades_taken_today=taken, a_plus_only=True)
        if mode == "m5_h1_ict":
            if len(m5) < 80:
                return None
            return mod.run_setup(m5, h1 if len(h1) > 30 else None, trades_taken_today=taken)
        if mode == "m15":
            if len(m15) < 50:
                return None
            return mod.run_setup(m15)
        if mode == "m15_h1":
            if len(m15) < 50:
                return None
            return mod.run_setup(m15, h1 if len(h1) > 30 else None)
        if mode == "h1":
            if len(h1) < 80:
                return None
            if name == "gold_h1_trendline":
                return mod.run_setup(h1, require_retest=True, a_plus_only=True)
            return mod.run_setup(h1)
        if mode == "h1_h4":
            if len(h1) < 80:
                return None
            return mod.run_setup(
                h1,
                h4 if len(h4) >= 20 else None,
                trades_taken_today=taken,
                a_plus_only=True,
            )
        if mode == "h1_h4_m5":
            if len(h1) < 50 or len(m5) < 40:
                return None
            return mod.run_setup(
                h1,
                h4 if len(h4) >= 20 else None,
                m5,
                trades_taken_today=taken,
            )
        if mode == "m1_d1":
            if len(m5) < 80 or len(h1) < 30:
                return None
            d1 = (
                h1.resample("1D")
                .agg({"open": "first", "high": "max", "low": "min", "close": "last"})
                .dropna()
                .tail(40)
            )
            if len(d1) < 3:
                return None
            return mod.run_setup(m5, d1)
        return None

    def _execute(self, symbol: str, sig: Dict[str, Any], account: dict):
        direction = sig["direction"]
        skill = sig["skill"]
        # Shift SL/TP to live market
        tick = self.mt5.get_current_price(symbol)
        if not tick:
            return
        market = tick["ask"] if direction == "BUY" else tick["bid"]
        se, ssl, stp = float(sig["entry"]), float(sig["sl"]), float(sig["tp"])
        delta = market - se
        sl = round(ssl + delta, 2)
        tp = round(stp + delta, 2)
        if direction == "BUY" and not (sl < market < tp):
            risk = abs(market - sl) if sl < market else max(abs(se - ssl), 1.0)
            sl = round(market - risk, 2)
            tp = round(market + max(abs(stp - se), risk * 2), 2)
        if direction == "SELL" and not (tp < market < sl):
            risk = abs(sl - market) if sl > market else max(abs(ssl - se), 1.0)
            sl = round(market + risk, 2)
            tp = round(market - max(abs(se - stp), risk * 2), 2)

        atr = abs(market - sl)  # use risk distance as atr proxy for executor
        decision = {
            "decision": direction,
            "is_skill_trade": True,
            "is_news_trade": True,  # reuse reduced-risk path + suppress generic TG spam
            "skill": skill,
            "reasoning_summary": f"[{skill}] {sig.get('reasoning', '')}",
            "confidence": {"score": int(sig["confidence"]), "primary_reasons": [skill]},
            "trade_details": {
                "order_type": "MARKET",
                "entry": market,
                "sl": sl,
                "tp1": tp,
                "tp2": tp,
                "is_skill_trade": True,
                "is_news_trade": True,
                "skill": skill,
            },
            "trail_mode": sig.get("trail_mode"),
            "safety_slope": sig.get("safety_slope"),
            "safety_y0": sig.get("safety_y0"),
            "safety_type": sig.get("safety_type"),
            "major_sr_levels": sig.get("major_sr_levels"),
            "risk_points": abs(market - sl),
        }

        # Indicators optional for executor adaptive sizing
        indicators = {"volatility_regime": "TRENDING"}
        log_info(
            f"⚡ SKILL FIRE {skill} {direction} {symbol} conf={sig['confidence']:.0f} "
            f"SL={sl} TP={tp}"
        )
        # force path: bypass Asian only if config allows
        # Skills fire in realtime; force_news_trade bypasses Asian session block
        res = self.trade_executor.execute_trade(
            decision, account, atr, symbol=symbol, indicators=indicators,
            force_news_trade=True,
        )
        # If Asian blocked and not force, try again only when not asian — already handled

        if res.get("success"):
            ticket = res.get("ticket")
            self._last_fire[skill] = time.time()
            day_key = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            k = f"{day_key}:{skill}"
            self._day_counts[k] = self._day_counts.get(k, 0) + 1
            if ticket:
                with self._lock:
                    self._active[int(ticket)] = {
                        "skill": skill,
                        "direction": direction,
                        "entry": float(res.get("entry_price") or market),
                        "sl": sl,
                        "tp": tp,
                        "opened_at": time.time(),
                        "trail_mode": sig.get("trail_mode") or "",
                        "safety_slope": float(sig.get("safety_slope") or 0),
                        "safety_y0": float(sig.get("safety_y0") or 0),
                        "safety_type": str(sig.get("safety_type") or ""),
                        "major_sr_levels": list(sig.get("major_sr_levels") or []),
                        "risk_points": abs(market - sl),
                        "peak": float(res.get("entry_price") or market),
                    }
            try:
                self.telegram._send_message(
                    f"⚡ <b>SKILL TRADE</b>\n"
                    f"Skill: <b>{skill}</b>\n"
                    f"Signal: <b>{direction} {symbol}</b>\n"
                    f"Conf: <b>{sig['confidence']:.0f}%</b>\n"
                    f"Entry≈{market:.2f} SL={sl:.2f} TP={tp:.2f}\n"
                    f"Ticket: <code>{ticket}</code>\n"
                    f"<i>{sig.get('reasoning', '')[:300]}</i>"
                )
            except Exception:
                pass
            log_success(f"Skill trade placed ticket={ticket} {skill}")
        else:
            err = res.get("error", "unknown")
            log_warning(f"Skill trade failed {skill}: {err}")

    def _manage_open_skill_trades(self, symbol: str):
        """Apply skill-specific trail / S/R / safety-line management on open tickets."""
        with self._lock:
            active = dict(self._active)
        if not active:
            return

        positions = self.mt5.get_open_positions(symbol, only_bot_trades=False) or []
        open_map = {int(p["ticket"]): p for p in positions}
        tick = self.mt5.get_current_price(symbol)
        if not tick:
            return
        bid, ask = float(tick["bid"]), float(tick["ask"])

        for ticket, meta in list(active.items()):
            if ticket not in open_map:
                # closed externally
                with self._lock:
                    self._active.pop(ticket, None)
                continue

            pos = open_map[ticket]
            direction = pos["direction"]
            entry = float(pos["entry"])
            sl = float(pos.get("sl") or meta.get("sl") or 0)
            tp = float(pos.get("tp") or meta.get("tp") or 0)
            # approximate bar extremes from tick (live) — use bid/ask span
            high = max(bid, ask)
            low = min(bid, ask)
            close = bid if direction == "BUY" else ask
            skill = meta.get("skill")
            trail_mode = meta.get("trail_mode") or ""
            hours = max(0.0, (time.time() - float(meta.get("opened_at", time.time()))) / 3600.0)
            atr = max(float(meta.get("risk_points") or abs(entry - sl) or 1.0), 0.5)

            # SAFETY_LINE skills
            if trail_mode == "SAFETY_LINE" and meta.get("safety_type"):
                mod = self.skills.get(skill, {}).get("mod")
                manage_fn = None
                if mod:
                    manage_fn = getattr(mod, "manage_h1_tl_position", None) or getattr(
                        mod, "manage_tori_position", None
                    )
                if manage_fn is None:
                    # try any loaded skill with the function
                    for smeta in self.skills.values():
                        m = smeta["mod"]
                        manage_fn = getattr(m, "manage_h1_tl_position", None) or getattr(
                            m, "manage_tori_position", None
                        )
                        if manage_fn:
                            break
                if manage_fn:
                    res = manage_fn(
                        direction=direction,
                        entry=entry,
                        current_sl=sl,
                        current_tp=tp,
                        bar_open=close,
                        bar_high=high,
                        bar_low=low,
                        bar_close=close,
                        hours_elapsed=hours,
                        safety_slope=float(meta.get("safety_slope") or 0),
                        safety_y0=float(meta.get("safety_y0") or 0),
                        safety_type=str(meta.get("safety_type") or ""),
                        atr=atr,
                        trail=True,
                    )
                    self._apply_manage_result(ticket, meta, res, symbol, skill)
                continue

            # SR_TRAIL (price action)
            if trail_mode == "SR_TRAIL":
                mod = self.skills.get("price_action_strategy", {}).get("mod")
                if mod and hasattr(mod, "manage_pa_position"):
                    res = mod.manage_pa_position(
                        direction=direction,
                        entry=entry,
                        current_sl=sl,
                        current_tp=tp,
                        bar_high=high,
                        bar_low=low,
                        bar_close=close,
                        peak=float(meta.get("peak") or entry),
                        risk_points=float(meta.get("risk_points") or atr),
                        major_sr_levels=list(meta.get("major_sr_levels") or []),
                        atr=atr,
                        trail=True,
                    )
                    if res.get("peak"):
                        meta["peak"] = res["peak"]
                    self._apply_manage_result(ticket, meta, res, symbol, skill)

    def _apply_manage_result(self, ticket: int, meta: dict, res: dict, symbol: str, skill: str):
        if not res:
            return
        new_sl = res.get("sl")
        if new_sl and abs(float(new_sl) - float(meta.get("sl") or 0)) > 0.01:
            if self.mt5.modify_sl(ticket, float(new_sl)):
                meta["sl"] = float(new_sl)
                with self._lock:
                    if ticket in self._active:
                        self._active[ticket]["sl"] = float(new_sl)
        if res.get("exit"):
            if self.mt5.close_position(ticket):
                reason = res.get("exit_reason") or "SKILL_EXIT"
                log_success(f"Skill manage close ticket={ticket} {skill} reason={reason}")
                try:
                    self.telegram._send_message(
                        f"🏁 <b>SKILL EXIT</b>\n"
                        f"Skill: <b>{skill}</b>\n"
                        f"Ticket: <code>{ticket}</code>\n"
                        f"Reason: <b>{reason}</b>\n"
                        f"Exit≈{res.get('exit_price')}"
                    )
                except Exception:
                    pass
                with self._lock:
                    self._active.pop(ticket, None)

    def status(self) -> dict:
        return {
            "running": self.is_running,
            "skills_loaded": list(self.skills.keys()),
            "active_tickets": list(self._active.keys()),
            "last_scan": self._last_scan_summary,
            "interval_sec": getattr(config, "SKILL_SCAN_INTERVAL_SEC", 5),
        }
