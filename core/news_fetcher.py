import os
import time
import requests
from datetime import datetime, timedelta, timezone
import yfinance as yf
from utils.logger import log_error, log_info, log_warning
import config
from bs4 import BeautifulSoup

# ════════════════════════════════════════════════════════════════════════════
# FOREX FACTORY ENHANCED NEWS INTELLIGENCE v3.0
# ════════════════════════════════════════════════════════════════════════════

# High-impact event keywords — these move Gold hard
GOLD_CRITICAL_EVENTS = [
    "non-farm", "nfp", "fomc", "federal reserve", "interest rate", "cpi",
    "inflation", "gdp", "retail sales", "pce", "ism manufacturing",
    "ism services", "unemployment", "jolts", "fed chair", "powell",
    "treasury", "consumer confidence", "durable goods"
]

# USD Bullish news = Bearish for Gold
USD_BULLISH_KEYWORDS = [
    "rate hike", "hawkish", "strong gdp", "beat", "better than expected",
    "dollar rises", "strong jobs", "higher than forecast", "tightening",
    "rate stays higher", "fed hold", "above forecast", "surplus"
]

# USD Bearish news = Bullish for Gold
USD_BEARISH_KEYWORDS = [
    "rate cut", "dovish", "weak gdp", "miss", "worse than expected",
    "dollar falls", "weak jobs", "lower than forecast", "easing",
    "recession", "fed pivot", "below forecast", "deficit", "crisis",
    "geopolitical", "war", "inflation high", "safe haven demand"
]

# Gold-specific bullish headlines
GOLD_BULLISH_KW = [
    "rally", "surge", "rise", "safe haven", "rate cut", "geopolitical",
    "war", "crisis", "inflation high", "dollar falls", "fed pause",
    "gold demand", "buy", "higher", "record", "etf inflow", "central bank buying"
]

# Gold-specific bearish headlines
GOLD_BEARISH_KW = [
    "drop", "fall", "decline", "rate hike", "dollar strong", "risk on",
    "selloff", "dump", "hawkish", "tightening", "etf outflow", "lower", "sell"
]


class NewsFetcher:
    """
    Enhanced news intelligence with Forex Factory + World Monitor integration,
    pre/post-news timing, and economic surprise analysis.
    """

    def __init__(self):
        self.news_api_key = os.getenv("NEWS_API_KEY")
        self.calendar_cache = []
        self.last_calendar_fetch = None
        self.notified_events = set()
        self._previous_actual_values = {}  # Track previous actuals for surprise calc
        self._wm = None
        try:
            if getattr(config, "WORLDMONITOR_ENABLED", True):
                from core.worldmonitor_client import WorldMonitorClient
                self._wm = WorldMonitorClient()
        except Exception as e:
            log_warning(f"WorldMonitor client init failed: {e}")
            self._wm = None

    # ─────────────────────────────────────────────────────────────────────────
    # SECTION 1: FOREX FACTORY CALENDAR
    # ─────────────────────────────────────────────────────────────────────────

    def _trigger_webhook(self, event):
        """Triggers external automation via webhook for new news arrival."""
        if not config.NEWS_WEBHOOK_ENABLED or not config.NEWS_WEBHOOK_URL:
            return
        try:
            payload = {
                "source": "Forex Factory",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "event": event
            }
            log_info(f"Triggering news webhook for: {event['event_name']}")
            requests.post(config.NEWS_WEBHOOK_URL, json=payload, timeout=5)
        except Exception as e:
            log_error(f"Failed to trigger news webhook: {e}")

    def get_upcoming_events(self, hours_ahead=24) -> list:
        """Fetch economic calendar (Forex Factory primary, World Monitor merge)."""
        # Cache 10 minutes — tight enough for news-trade timing
        if self.last_calendar_fetch and (datetime.now() - self.last_calendar_fetch).total_seconds() < 600:
            return self._filter_events(self.calendar_cache, hours_ahead)

        try:
            log_info("Fetching economic calendar (Forex Factory + WorldMonitor)...")
            allowed_ccy = set(getattr(
                config, "NEWS_TRADE_CURRENCIES",
                ("USD", "EUR", "GBP", "JPY", "CAD", "AUD", "CNY", "CHF")
            ))
            events = []
            seen = set()

            # 1) World Monitor calendar (optional API key)
            if self._wm and getattr(self._wm, "enabled", False):
                for item in self._wm.get_economic_calendar():
                    try:
                        currency = item.get("currency", "")
                        if currency not in allowed_ccy:
                            continue
                        event_name = item.get("raw_event") or item.get("event_name", "")
                        event_date = item.get("time_utc", "")
                        importance = str(item.get("impact", "")).upper()
                        if importance not in ("HIGH", "MEDIUM", "LOW"):
                            importance = "MEDIUM"
                        forecast = item.get("forecast", "N/A")
                        previous = item.get("previous", "N/A")
                        actual = item.get("actual", None)
                        is_gold_critical = any(kw in str(event_name).lower() for kw in GOLD_CRITICAL_EVENTS)
                        deviation = self._compute_deviation(event_name, actual, forecast, previous)
                        key = f"{event_date}|{event_name}|{currency}"
                        if key in seen:
                            continue
                        seen.add(key)
                        event_data = {
                            "time_utc": event_date,
                            "event_name": f"[{currency}] {event_name}",
                            "currency": currency,
                            "impact": importance,
                            "forecast": forecast,
                            "previous": previous,
                            "actual": actual,
                            "deviation": deviation,
                            "is_gold_critical": is_gold_critical,
                            "gold_impact_direction": deviation.get("gold_direction", "NEUTRAL"),
                            "source": "WorldMonitor",
                        }
                        event_data.update(self.compute_event_gold_bias(event_data))
                        events.append(event_data)
                    except Exception:
                        continue

            # 2) Forex Factory (authoritative timestamps for red-folder)
            url = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
            headers = {'User-Agent': 'Mozilla/5.0'}
            res = requests.get(url, headers=headers, timeout=15)

            if res.status_code == 200:
                data = res.json()
                for item in data:
                    try:
                        currency = item.get("country", "")
                        importance = str(item.get("impact", "")).upper()
                        event_name = item.get("title", "")
                        event_date = item.get("date", "")
                        forecast = item.get("forecast", "N/A")
                        previous = item.get("previous", "N/A")
                        actual = item.get("actual", None)

                        if currency not in allowed_ccy:
                            continue

                        is_gold_critical = any(
                            kw in event_name.lower() for kw in GOLD_CRITICAL_EVENTS
                        )
                        deviation = self._compute_deviation(
                            event_name, actual, forecast, previous
                        )
                        key = f"{event_date}|{event_name}|{currency}"
                        if key in seen:
                            for existing in events:
                                en = existing.get("event_name", "")
                                if (existing.get("currency") == currency
                                        and event_name in en):
                                    existing["impact"] = importance
                                    existing["forecast"] = forecast
                                    existing["previous"] = previous
                                    existing["actual"] = actual
                                    existing["deviation"] = deviation
                                    existing["time_utc"] = event_date or existing.get("time_utc")
                                    existing["source"] = "ForexFactory+WorldMonitor"
                                    existing.update(self.compute_event_gold_bias(existing))
                                    break
                            continue
                        seen.add(key)

                        event_data = {
                            "time_utc": event_date,
                            "event_name": f"[{currency}] {event_name}",
                            "currency": currency,
                            "impact": importance,
                            "forecast": forecast,
                            "previous": previous,
                            "actual": actual,
                            "deviation": deviation,
                            "is_gold_critical": is_gold_critical,
                            "gold_impact_direction": deviation.get("gold_direction", "NEUTRAL"),
                            "source": "ForexFactory",
                        }
                        event_data.update(self.compute_event_gold_bias(event_data))
                        events.append(event_data)

                        event_hash = f"{event_date}_{event_name}_{currency}"
                        if event_hash not in self.notified_events:
                            if importance in ["HIGH", "MEDIUM"]:
                                self._trigger_webhook(event_data)
                            self.notified_events.add(event_hash)
                    except Exception:
                        continue

            if not events:
                return self._get_legacy_calendar(hours_ahead)

            self.calendar_cache = events
            self.last_calendar_fetch = datetime.now()
            return self._filter_events(events, hours_ahead)

        except Exception as e:
            log_warning(f"Calendar fetch failed: {e}. Using legacy fallback.")
            return self._get_legacy_calendar(hours_ahead)

    def compute_event_gold_bias(self, event: dict) -> dict:
        """
        Pre-release gold bias from forecast vs previous + event type.
        Returns trade direction (BUY/SELL/HOLD), bias label, reasoning, expected target.
        """
        name = (event.get("event_name") or event.get("raw_event") or "").lower()
        currency = (event.get("currency") or "USD").upper()
        forecast = event.get("forecast", "N/A")
        previous = event.get("previous", "N/A")
        impact = str(event.get("impact", "")).upper()

        is_inverse = any(kw in name for kw in
                         ["unemployment", "jobless claims", "deficit", "debt", "claims"])
        is_rate = any(kw in name for kw in
                      ["interest rate", "rate decision", "fomc", "fed funds", "cash rate", "refi"])
        is_inflation = any(kw in name for kw in ["cpi", "ppi", "pce", "inflation"])
        is_jobs = any(kw in name for kw in ["non-farm", "nfp", "payroll", "employment", "jolts", "adp"])

        consensus_usd = "NEUTRAL"
        consensus_detail = "No clear forecast vs previous comparison."
        try:
            def clean_num(val):
                if val is None or str(val) in ["N/A", "", "nan", "None"]:
                    return None
                s = str(val).replace("%", "").replace("K", "").replace(
                    "M", "").replace("B", "").replace(",", "").strip()
                return float(s)

            f = clean_num(forecast)
            p = clean_num(previous)
            if f is not None and p is not None:
                if f > p:
                    consensus_usd = "BEARISH" if is_inverse else "BULLISH"
                    consensus_detail = (
                        f"Forecast ({forecast}) > Previous ({previous}) → "
                        f"{'weaker' if is_inverse else 'stronger'} {currency} expected"
                    )
                elif f < p:
                    consensus_usd = "BULLISH" if is_inverse else "BEARISH"
                    consensus_detail = (
                        f"Forecast ({forecast}) < Previous ({previous}) → "
                        f"{'stronger' if is_inverse else 'weaker'} {currency} expected"
                    )
                else:
                    consensus_usd = "NEUTRAL"
                    consensus_detail = f"Forecast in-line with previous ({forecast})."
        except Exception:
            pass

        gold_bias = "NEUTRAL"
        trade_direction = "HOLD"
        if currency == "USD":
            if consensus_usd == "BULLISH":
                gold_bias = "BEARISH"
                trade_direction = "SELL"
            elif consensus_usd == "BEARISH":
                gold_bias = "BULLISH"
                trade_direction = "BUY"
        else:
            if consensus_usd == "BEARISH":
                gold_bias = "BULLISH"
                trade_direction = "BUY"
            elif consensus_usd == "BULLISH":
                gold_bias = "BEARISH"
                trade_direction = "SELL"

        if trade_direction == "HOLD" and is_rate and currency == "USD":
            gold_bias = "NEUTRAL"
            trade_direction = "HOLD"
            consensus_detail = "Rate decision without numeric edge — wait for statement tone."

        event_type = "MACRO"
        if is_jobs:
            event_type = "JOBS"
        elif is_inflation:
            event_type = "INFLATION"
        elif is_rate:
            event_type = "RATES"
        elif is_inverse:
            event_type = "LABOR_SOFT"

        if impact == "HIGH":
            expected_move = 12.0 if event_type in ("JOBS", "INFLATION", "RATES") else 8.0
        elif impact == "MEDIUM":
            expected_move = 4.0
        else:
            expected_move = 2.0

        if trade_direction == "BUY":
            target_note = f"Gold expected UP ~{expected_move:.0f} pts if consensus holds / miss surprises"
        elif trade_direction == "SELL":
            target_note = f"Gold expected DOWN ~{expected_move:.0f} pts if consensus holds / beat surprises"
        else:
            target_note = f"No directional edge pre-release; post-spike range ~{expected_move:.0f} pts possible"

        reasoning = (
            f"{event.get('event_name', 'Event')} | Impact={impact} | Type={event_type}. "
            f"{consensus_detail}. "
            f"Implied gold bias: {gold_bias}. "
            f"Plan: {trade_direction if trade_direction != 'HOLD' else 'WAIT'} "
            f"into red-folder volatility with reduced risk."
        )

        return {
            "pre_release_gold_bias": gold_bias,
            "pre_release_trade_direction": trade_direction,
            "pre_release_reasoning": reasoning,
            "expected_gold_move_pts": expected_move,
            "expected_target_note": target_note,
            "consensus_currency": consensus_usd,
            "event_type": event_type,
            "is_red_folder": impact == "HIGH",
        }

    def event_key(self, event: dict) -> str:
        """Stable unique key for de-duplicating alerts / entries."""
        return f"{event.get('time_utc')}|{event.get('event_name')}|{event.get('currency')}"

    def get_future_events(self, hours_ahead=48, impacts=None) -> list:
        """Upcoming (not past) calendar events filtered by impact levels."""
        impacts = impacts or list(getattr(config, "NEWS_ALERT_IMPACTS", ("HIGH", "MEDIUM")))
        impacts = {str(i).upper() for i in impacts}
        events = self.get_upcoming_events(hours_ahead=hours_ahead)
        out = []
        for e in events:
            if e.get("is_past"):
                continue
            if str(e.get("impact", "")).upper() not in impacts:
                continue
            if "pre_release_trade_direction" not in e:
                e.update(self.compute_event_gold_bias(e))
            out.append(e)
        return out

    def get_events_in_window(self, target_minutes: float, window_sec: float = 45,
                             impacts=None, hours_ahead=6) -> list:
        """Events whose release is target_minutes ± window_sec away."""
        impacts = impacts or ("HIGH", "MEDIUM")
        impacts = {str(i).upper() for i in impacts}
        events = self.get_upcoming_events(hours_ahead=hours_ahead)
        matched = []
        target_sec = target_minutes * 60.0
        for e in events:
            if e.get("is_past"):
                continue
            if str(e.get("impact", "")).upper() not in impacts:
                continue
            mins = e.get("minutes_from_now")
            if mins is None:
                continue
            diff_sec = abs(mins * 60.0 - target_sec)
            if diff_sec <= window_sec:
                if "pre_release_trade_direction" not in e:
                    e.update(self.compute_event_gold_bias(e))
                e["seconds_to_release"] = round(mins * 60.0, 1)
                matched.append(e)
        return matched

    def _compute_deviation(self, event_name: str, actual, forecast, previous) -> dict:
        """
        Computes the economic surprise (deviation) from forecast.
        Returns direction of likely market impact on Gold.
        """
        if actual is None or actual == "" or actual == "N/A":
            return {"has_actual": False, "gold_direction": "NEUTRAL", "surprise": "NONE"}

        try:
            # Clean numeric strings (remove %, K, M, B suffixes)
            def clean_num(val):
                if val is None or str(val) in ["N/A", "", "nan"]:
                    return None
                s = str(val).replace("%", "").replace("K", "000").replace(
                    "M", "000000").replace("B", "000000000").replace(",", "").strip()
                return float(s)

            actual_n = clean_num(actual)
            forecast_n = clean_num(forecast)
            previous_n = clean_num(previous)

            if actual_n is None:
                return {"has_actual": False, "gold_direction": "NEUTRAL", "surprise": "NONE"}

            # Determine if beat or miss
            beat_forecast = None
            if forecast_n is not None:
                beat_forecast = actual_n > forecast_n

            # For employment data: higher actual = stronger USD = bearish Gold
            # For unemployment: higher actual = weaker USD = bullish Gold
            is_inverse = any(kw in event_name.lower() for kw in
                             ["unemployment", "jobless claims", "deficit", "debt"])

            # Calculate surprise magnitude
            if forecast_n is not None and forecast_n != 0:
                surprise_pct = abs((actual_n - forecast_n) / abs(forecast_n)) * 100
            else:
                surprise_pct = 0

            surprise_level = "MAJOR" if surprise_pct > 20 else (
                "SIGNIFICANT" if surprise_pct > 10 else (
                    "MINOR" if surprise_pct > 2 else "INLINE"
                )
            )

            # Gold direction logic
            if beat_forecast is None:
                gold_direction = "NEUTRAL"
            elif beat_forecast:
                # Better than expected data
                gold_direction = "BULLISH" if is_inverse else "BEARISH"  # Strong USD = Bearish Gold
            else:
                # Worse than expected data
                gold_direction = "BEARISH" if is_inverse else "BULLISH"  # Weak USD = Bullish Gold

            deviation_str = ""
            if forecast_n is not None and actual_n is not None:
                diff = actual_n - forecast_n
                deviation_str = f"A:{actual} vs F:{forecast} (Δ{'+' if diff >= 0 else ''}{diff:.2f})"

            return {
                "has_actual": True,
                "actual": actual,
                "forecast": forecast,
                "surprise_pct": round(surprise_pct, 2),
                "surprise_level": surprise_level,
                "beat_forecast": beat_forecast,
                "gold_direction": gold_direction,
                "deviation_str": deviation_str,
                "description": (
                    f"SURPRISE {surprise_level}: {deviation_str}. "
                    f"Gold likely to go {'UP (Bullish)' if gold_direction == 'BULLISH' else 'DOWN (Bearish)' if gold_direction == 'BEARISH' else 'SIDEWAYS'}."
                )
            }
        except Exception as e:
            return {"has_actual": False, "gold_direction": "NEUTRAL", "surprise": "NONE", "error": str(e)}

    def _filter_events(self, events, hours_ahead):
        now = datetime.now(timezone.utc)
        future = now + timedelta(hours=hours_ahead)
        past = now - timedelta(hours=2)  # Include recent past events for context
        filtered = []
        for e in events:
            try:
                dt = datetime.fromisoformat(e['time_utc'])
                dt_utc = dt.astimezone(timezone.utc)
                if past <= dt_utc <= future:
                    # Add timing info
                    minutes_away = (dt_utc - now).total_seconds() / 60
                    e['minutes_from_now'] = round(minutes_away, 1)
                    e['is_past'] = minutes_away < 0
                    e['is_imminent'] = 0 <= minutes_away <= 15
                    filtered.append(e)
            except Exception:
                continue
        # Sort by time
        return sorted(filtered, key=lambda x: x.get('minutes_from_now', 9999))

    def _get_legacy_calendar(self, hours_ahead):
        """Legacy DailyFX scraper as fallback."""
        try:
            headers = {'User-Agent': 'Mozilla/5.0'}
            url = "https://www.dailyfx.com/economic-calendar"
            res = requests.get(url, headers=headers, timeout=15)
            events = []
            if res.status_code == 200:
                soup = BeautifulSoup(res.text, 'html.parser')
                rows = soup.find_all('div', class_='dfx-economicCalendar__eventRow')
                for row in rows:
                    try:
                        time_str = row.get('data-time')
                        currency = row.find('div', class_='dfx-economicCalendar__currency').text.strip()
                        importance = row.get('data-importance').upper()
                        event_name = row.find('div', class_='dfx-economicCalendar__eventTitle').text.strip()
                        if currency == "USD" and importance == "HIGH":
                            events.append({
                                "time_utc": time_str,
                                "event_name": event_name,
                                "currency": currency,
                                "impact": "HIGH",
                                "forecast": "N/A",
                                "previous": "N/A",
                                "actual": None,
                                "deviation": {"has_actual": False, "gold_direction": "NEUTRAL"},
                                "is_gold_critical": True,
                                "gold_impact_direction": "NEUTRAL"
                            })
                    except Exception:
                        continue
            return self._filter_events(events, hours_ahead)
        except Exception:
            return []

    # ─────────────────────────────────────────────────────────────────────────
    # SECTION 2: PRE/POST NEWS TIMING INTELLIGENCE
    # ─────────────────────────────────────────────────────────────────────────

    def get_pre_news_entry_window(self, lead_minutes_min=5, lead_minutes_max=12) -> dict:
        """
        Determines if we're in the SMC pre-news entry window.
        The SMC pre-news strategy: 5–12 minutes before HIGH impact news,
        identify which side has more retail liquidity, enter contrarian.

        Returns dict with window status and entry bias.
        """
        events = self.get_upcoming_events(hours_ahead=1)
        high_impact = [e for e in events if e.get('impact') == 'HIGH'
                       and not e.get('is_past', False)]

        if not high_impact:
            return {
                "active": False,
                "event": None,
                "minutes_to_news": None,
                "entry_bias": "NONE",
                "strategy": "NONE"
            }

        next_event = high_impact[0]
        minutes_away = next_event.get('minutes_from_now', 999)

        if lead_minutes_min <= minutes_away <= lead_minutes_max:
            # Pre-news window active
            # Strategy: Enter contrarian to retail consensus
            # USD bullish expected → Retail sells Gold → Smart money buys before news spike
            # USD bearish expected → Retail buys Gold → Smart money sells before reversal
            forecast = str(next_event.get('forecast', ''))
            previous = str(next_event.get('previous', ''))

            # Simple consensus: if forecast > previous, market expects USD bullish
            try:
                f = float(forecast.replace('%', '').replace('K', ''))
                p = float(previous.replace('%', '').replace('K', ''))
                consensus_usd = "BULLISH" if f > p else "BEARISH"
            except Exception:
                consensus_usd = "NEUTRAL"

            # Pre-news contrarian: fade the expected move initially
            if consensus_usd == "BULLISH":
                entry_bias = "BUY"  # Retail expects Gold down → Smart money buys the dip
                strategy = "PRE_NEWS_CONTRARIAN_BUY: Retail expects USD rally → Gold dip → Buy the sweep of SSL"
            elif consensus_usd == "BEARISH":
                entry_bias = "SELL"  # Retail expects Gold up → Smart money sells the spike
                strategy = "PRE_NEWS_CONTRARIAN_SELL: Retail expects USD fall → Gold spike → Sell the sweep of BSL"
            else:
                entry_bias = "NEUTRAL"
                strategy = "PRE_NEWS_NEUTRAL: No clear consensus. Wait for news release."

            return {
                "active": True,
                "event": next_event['event_name'],
                "minutes_to_news": round(minutes_away, 1),
                "entry_bias": entry_bias,
                "consensus_usd": consensus_usd,
                "strategy": strategy,
                "lot_recommendation": "MIN_LOT",  # Always use minimum lots for news
                "risk_note": "Use MINIMUM lot size. Spreads widen 3-10x during news."
            }

        # Not in pre-news window, but news is close — report warning
        if minutes_away <= 15:
            return {
                "active": False,
                "warning": True,
                "event": next_event['event_name'],
                "minutes_to_news": round(minutes_away, 1),
                "entry_bias": "NONE",
                "strategy": f"NEWS_IMMINENT: {next_event['event_name']} in {round(minutes_away, 1)} min. Entering pre-window in {round(minutes_away - lead_minutes_max, 1)} min."
            }

        return {
            "active": False,
            "event": next_event['event_name'] if next_event else None,
            "minutes_to_news": round(minutes_away, 1) if next_event else None,
            "entry_bias": "NONE",
            "strategy": "NONE"
        }

    def get_post_news_reaction_window(self, post_minutes=20) -> dict:
        """
        Detects if we're in the post-news reaction window (0–20 min after HIGH impact).
        The post-news SMC strategy: wait for initial spike to complete, then
        enter on the FVG/OB retest in the direction of the actual vs forecast surprise.
        """
        events = self.get_upcoming_events(hours_ahead=0)  # Past events
        recent_past = [e for e in events if e.get('is_past', False)
                       and e.get('impact') == 'HIGH'
                       and abs(e.get('minutes_from_now', -999)) <= post_minutes]

        if not recent_past:
            return {"active": False, "event": None, "post_direction": "NONE"}

        last_event = recent_past[-1]  # Most recent past event
        minutes_ago = abs(last_event.get('minutes_from_now', 0))
        deviation = last_event.get('deviation', {})

        post_direction = deviation.get('gold_direction', 'NEUTRAL')
        surprise_level = deviation.get('surprise_level', 'NONE')

        if surprise_level in ['MAJOR', 'SIGNIFICANT']:
            strategy = (
                f"POST_NEWS_CONTINUATION: {surprise_level} surprise. "
                f"Enter {'BUY' if post_direction == 'BULLISH' else 'SELL'} on first pullback to M5 FVG/OB."
            )
        elif surprise_level == 'MINOR':
            strategy = "POST_NEWS_FADE: Minor surprise. Fade the initial spike. Wait for structure."
        else:
            strategy = "POST_NEWS_WAIT: In-line result. Choppy market. No trade zone."

        return {
            "active": True,
            "event": last_event['event_name'],
            "minutes_ago": round(minutes_ago, 1),
            "post_direction": post_direction,
            "surprise_level": surprise_level,
            "deviation_str": deviation.get('deviation_str', ''),
            "strategy": strategy,
            "minutes_remaining_in_window": round(post_minutes - minutes_ago, 1)
        }

    def is_news_blackout(self) -> bool:
        """
        Returns True if we should NOT enter new trades.
        Blackout: 2 minutes before to 5 minutes after any HIGH impact event.
        """
        if getattr(config, "AVOID_NEWS_TRADING", False) is False:
            return False

        events = self.get_upcoming_events(hours_ahead=1)
        before_min = getattr(config, "AVOID_NEWS_MINUTES_BEFORE", 2)
        after_min = getattr(config, "AVOID_NEWS_MINUTES_AFTER", 5)

        for e in events:
            if e.get('impact') != 'HIGH':
                continue
            mins = e.get('minutes_from_now', 999)
            if -after_min <= mins <= before_min:
                return True
        return False

    def get_imminent_high_impact_news(self, lead_minutes=6) -> list:
        """Finds Red Folder news events that are exactly X minutes away."""
        events = self.get_upcoming_events(hours_ahead=1)
        if not events:
            return []

        imminent = []
        now = datetime.now(timezone.utc)

        for e in events:
            if e['impact'] == "HIGH":
                try:
                    dt = datetime.fromisoformat(e['time_utc'])
                    dt_utc = dt.astimezone(timezone.utc)
                    diff_seconds = (dt_utc - now).total_seconds()

                    # Window of +/- 60 seconds around the target lead time
                    target_seconds = lead_minutes * 60
                    if target_seconds - 60 <= diff_seconds <= target_seconds + 60:
                        e['minutes_remaining'] = round(diff_seconds / 60, 1)
                        imminent.append(e)
                except Exception:
                    continue
        return imminent

    def get_weekly_high_impact_events(self) -> list:
        """Returns all HIGH impact events for this week for AI planning context."""
        try:
            url = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
            headers = {'User-Agent': 'Mozilla/5.0'}
            res = requests.get(url, headers=headers, timeout=15)
            if res.status_code != 200:
                return []

            data = res.json()
            high_impact = []
            for item in data:
                if (item.get("impact", "").upper() == "HIGH" and
                        item.get("country", "") == "USD"):
                    high_impact.append({
                        "time_utc": item.get("date", ""),
                        "event_name": item.get("title", ""),
                        "forecast": item.get("forecast", "N/A"),
                        "previous": item.get("previous", "N/A"),
                        "actual": item.get("actual", None),
                        "is_gold_critical": any(
                            kw in item.get("title", "").lower()
                            for kw in GOLD_CRITICAL_EVENTS
                        )
                    })
            return high_impact[:10]  # Top 10 for token efficiency
        except Exception as e:
            log_warning(f"Failed to fetch weekly events: {e}")
            return []

    # ─────────────────────────────────────────────────────────────────────────
    # SECTION 3: REAL-TIME GEOPOLITICAL FEEDS & RISK SCORING (World Monitor style)
    # ─────────────────────────────────────────────────────────────────────────

    def fetch_gdelt_news(self) -> list:
        """
        Queries GDELT DOC API for real-time global geopolitical/financial intelligence.
        No API key required. Results are cached for 15 minutes to avoid log spam
        when the GDELT API is temporarily unavailable.
        """
        # ── Cache check: reuse result for 15 minutes to prevent repeated timeouts ──
        cache_ttl = 900  # 15 minutes in seconds
        if hasattr(self, '_gdelt_cache') and hasattr(self, '_gdelt_cache_ts'):
            if (time.time() - self._gdelt_cache_ts) < cache_ttl:
                return self._gdelt_cache  # Return cached result silently

        try:
            query = getattr(config, "GDELT_QUERY", "gold OR xau OR usd OR geopolitical OR war OR conflict OR sanctions")
            url = f"https://api.gdeltproject.org/api/v2/doc/doc?query={requests.utils.quote(query)}&mode=ArticleList&format=json&maxrecords=10"
            headers = {'User-Agent': 'Mozilla/5.0'}
            res = requests.get(url, headers=headers, timeout=8)

            articles = []
            if res.status_code == 200 and res.text.strip():
                try:
                    data = res.json()
                except Exception:
                    data = {}
                for item in data.get('articles', []):
                    title = item.get('title', '')
                    source = item.get('source', '')
                    url_link = item.get('url', '')
                    pub_date = item.get('seendate', '')

                    sentiment = "NEUTRAL"
                    title_lower = title.lower()
                    if any(kw in title_lower for kw in GOLD_BULLISH_KW):
                        sentiment = "BULLISH"
                    elif any(kw in title_lower for kw in GOLD_BEARISH_KW):
                        sentiment = "BEARISH"

                    articles.append({
                        "headline": title,
                        "source": source,
                        "url": url_link,
                        "time": pub_date,
                        "sentiment": sentiment,
                        "source_type": "GDELT"
                    })

            # Update cache (even on empty result, to suppress repeated warnings)
            self._gdelt_cache = articles
            self._gdelt_cache_ts = time.time()
            return articles

        except Exception as e:
            log_warning(f"GDELT fetch failed (will retry in 15 min): {e}")
            # Cache the failure so we don't hammer a dead endpoint every tick
            self._gdelt_cache = []
            self._gdelt_cache_ts = time.time()
            return []

    def fetch_google_news_rss(self) -> list:
        """
        Queries Google News RSS search for real-time geopolitical conflict updates.
        No API key required.
        """
        try:
            query = getattr(config, "GOOGLE_NEWS_GEOPOLITICAL_QUERY", "geopolitical conflict war")
            url = f"https://news.google.com/rss/search?q={requests.utils.quote(query)}&hl=en-US&gl=US&ceid=US:en"
            headers = {'User-Agent': 'Mozilla/5.0'}
            res = requests.get(url, headers=headers, timeout=10)
            
            articles = []
            if res.status_code == 200:
                soup = BeautifulSoup(res.text, 'xml')
                items = soup.find_all('item')
                for item in items[:10]:
                    title = item.find('title').text if item.find('title') else ""
                    link = item.find('link').text if item.find('link') else ""
                    pub_date = item.find('pubDate').text if item.find('pubDate') else ""
                    source = item.find('source').text if item.find('source') else "Unknown"
                    
                    sentiment = "NEUTRAL"
                    title_lower = title.lower()
                    if any(kw in title_lower for kw in GOLD_BULLISH_KW):
                        sentiment = "BULLISH"
                    elif any(kw in title_lower for kw in GOLD_BEARISH_KW):
                        sentiment = "BEARISH"
                        
                    articles.append({
                        "headline": title,
                        "source": source,
                        "url": link,
                        "time": pub_date,
                        "sentiment": sentiment,
                        "source_type": "RSS"
                    })
            return articles
        except Exception as e:
            log_warning(f"Google News RSS fetch failed: {e}")
            return []

    def fetch_ucdp_news(self) -> list:
        """Fetches from UCDP API if credentials are configured."""
        token = getattr(config, "UCDP_ACCESS_TOKEN", "")
        if not token:
            return []
        try:
            url = "https://api.ucdp.uu.se/v1/gedevents/23.1?pagesize=10"
            headers = {"Authorization": f"Token {token}", "Content-Type": "application/json"}
            res = requests.get(url, headers=headers, timeout=10)
            events = []
            if res.status_code == 200:
                data = res.json().get("data", [])
                for item in data:
                    events.append({
                        "headline": f"Conflict event: {item.get('side_a')} vs {item.get('side_b')} in {item.get('location')}",
                        "source": "UCDP",
                        "time": str(item.get('year', '')),
                        "sentiment": "BULLISH",
                        "source_type": "UCDP",
                        "fatalities": item.get("best_fatality_estimate", 0)
                    })
            return events
        except Exception as e:
            log_warning(f"UCDP fetch failed: {e}")
            return []

    def fetch_acled_news(self) -> list:
        """Fetches from ACLED API if credentials are configured."""
        key = getattr(config, "ACLED_API_KEY", "")
        email = getattr(config, "ACLED_EMAIL", "")
        if not key or not email:
            return []
        try:
            url = f"https://api.acleddata.com/acled/read.json?key={key}&email={email}&limit=10"
            res = requests.get(url, timeout=10)
            events = []
            if res.status_code == 200:
                data = res.json().get("data", [])
                for item in data:
                    events.append({
                        "headline": f"Protest/Violence: {item.get('event_type')} in {item.get('location')} ({item.get('actor1')})",
                        "source": "ACLED",
                        "time": item.get('event_date', ''),
                        "sentiment": "BULLISH",
                        "source_type": "ACLED",
                        "fatalities": int(item.get("fatalities", 0))
                    })
            return events
        except Exception as e:
            log_warning(f"ACLED fetch failed: {e}")
            return []

    def get_geopolitical_risk_score(self, gdelt_articles=None, rss_articles=None, ucdp_events=None, acled_events=None) -> dict:
        """
        Aggregates news from GDELT, RSS, UCDP, and ACLED to calculate a unified Geopolitical Risk Score (0-100).
        """
        gdelt = gdelt_articles or []
        rss = rss_articles or []
        ucdp = ucdp_events or []
        acled = acled_events or []
        
        all_events = gdelt + rss + ucdp + acled
        if not all_events:
            return {"score": 0.0, "status": "LOW", "description": "No recent geopolitical events found."}
            
        risk_keywords = [
            "war", "conflict", "escalat", "crisis", "sanction", "military",
            "missile", "strike", "attack", "invasion", "casualty", "death",
            "bomb", "threat", "nuclear", "shoot", "retaliat", "combat"
        ]
        
        critical_count = 0
        gold_bullish_count = 0
        
        for e in all_events:
            headline = e.get("headline", "").lower()
            if any(kw in headline for kw in risk_keywords):
                critical_count += 1
            if e.get("sentiment") == "BULLISH":
                gold_bullish_count += 1
                
        # Calculate scores
        base_score = min(critical_count * 12.5, 60.0)  # max 60 points for keyword matches
        sentiment_ratio = gold_bullish_count / len(all_events) if all_events else 0
        sentiment_score = sentiment_ratio * 40.0        # max 40 points for gold-bullish bias
        
        total_score = round(base_score + sentiment_score, 1)
        
        status = "LOW"
        if total_score >= 75.0:
            status = "EXTREME"
        elif total_score >= 50.0:
            status = "HIGH"
        elif total_score >= 25.0:
            status = "MEDIUM"
            
        description = (
            f"Geopolitical Risk Level: {status} ({total_score}/100). "
            f"Detected {critical_count} risk-related headlines out of {len(all_events)} analyzed. "
            f"Gold safe-haven sentiment: {gold_bullish_count} bullish."
        )
        
        return {
            "score": total_score,
            "status": status,
            "critical_headlines_count": critical_count,
            "total_headlines_count": len(all_events),
            "description": description
        }

    # ─────────────────────────────────────────────────────────────────────────
    # SECTION 4: COMPLETE NEWS CONTEXT FOR AI & STRATEGY
    # ─────────────────────────────────────────────────────────────────────────

    def get_news_context_for_ai(self) -> dict:
        """
        Builds a complete, structured news context package.
        This is the master function that aggregates all news intelligence.
        """
        try:
            # Fetch worldmonitor style geopolitical events
            gdelt = self.fetch_gdelt_news()
            rss = self.fetch_google_news_rss()
            ucdp = self.fetch_ucdp_news()
            acled = self.fetch_acled_news()

            # World Monitor intelligence bundle (calendar/gold/digests when key works)
            wm_bundle = {}
            wm_headlines = []
            wm_gold = {}
            if self._wm and getattr(self._wm, "enabled", False):
                try:
                    wm_bundle = self._wm.get_intelligence_bundle()
                    wm_headlines = (
                        (wm_bundle.get("finance_headlines") or [])
                        + (wm_bundle.get("commodity_headlines") or [])
                    )
                    wm_gold = wm_bundle.get("gold_intelligence") or {}
                except Exception as wm_err:
                    log_warning(f"WorldMonitor bundle failed: {wm_err}")

            # Compute Geopolitical Risk Score (include WM headlines)
            geo_risk = self.get_geopolitical_risk_score(
                gdelt, rss + wm_headlines, ucdp, acled
            )

            # Upcoming events (next 24 hours) - High and Medium impact
            upcoming = self.get_upcoming_events(hours_ahead=24)
            upcoming_filtered = [e for e in upcoming
                                 if e.get('impact') in ['HIGH', 'MEDIUM'] and not e.get('is_past')]
            recent_completed = [e for e in upcoming
                                if e.get('is_past') and abs(e.get('minutes_from_now', 999)) <= 60]

            # Pre/Post news windows
            pre_news = self.get_pre_news_entry_window()
            post_news = self.get_post_news_reaction_window()

            # News blackout status
            blackout = self.is_news_blackout()

            # Next high impact event
            next_high = next((e for e in upcoming if e.get('impact') == 'HIGH'
                              and not e.get('is_past')), None)

            # Build context summary
            active_news_strategy = "NORMAL_TRADING"
            if blackout:
                active_news_strategy = "NEWS_BLACKOUT"
            elif pre_news.get('active'):
                active_news_strategy = f"PRE_NEWS_ENTRY: {pre_news.get('strategy', '')}"
            elif post_news.get('active') and post_news.get('surprise_level') in ['MAJOR', 'SIGNIFICANT']:
                active_news_strategy = f"POST_NEWS_TRADE: {post_news.get('strategy', '')}"

            # Economic surprise from recent completed events
            recent_surprises = []
            for e in recent_completed:
                dev = e.get('deviation', {})
                if dev.get('has_actual') and dev.get('surprise_level') not in ['NONE', 'INLINE']:
                    recent_surprises.append({
                        "event": e['event_name'],
                        "surprise": dev.get('surprise_level'),
                        "gold_direction": dev.get('gold_direction'),
                        "deviation_str": dev.get('deviation_str', '')
                    })

            # Prefer WorldMonitor gold bias when available
            gold_bias = self._compute_overall_gold_bias(recent_surprises)
            if wm_gold.get("available") and wm_gold.get("gold_bias") in ("BULLISH", "BEARISH"):
                gold_bias = (
                    f"{wm_gold['gold_bias']} "
                    f"(WorldMonitor: {'; '.join(wm_gold.get('reasons', [])[:2]) or 'session data'})"
                )

            return {
                "active_strategy": active_news_strategy,
                "news_blackout": blackout,
                "pre_news_window": pre_news,
                "post_news_window": post_news,
                "geopolitical_risk": geo_risk,
                "gdelt_headlines": gdelt[:5],
                "rss_headlines": rss[:5],
                "worldmonitor_headlines": wm_headlines[:8],
                "worldmonitor_gold": wm_gold,
                "worldmonitor_enabled": bool(wm_bundle.get("enabled")),
                "next_high_impact": {
                    "event": next_high['event_name'] if next_high else None,
                    "minutes_away": next_high.get('minutes_from_now') if next_high else None,
                    "is_imminent": next_high.get('is_imminent', False) if next_high else False,
                    "is_gold_critical": next_high.get('is_gold_critical', False) if next_high else False,
                    "gold_bias": next_high.get('pre_release_gold_bias') if next_high else None,
                    "trade_direction": next_high.get('pre_release_trade_direction') if next_high else None,
                },
                "upcoming_high_impact": [
                    {
                        "event": e['event_name'],
                        "time_utc": e['time_utc'],
                        "minutes_away": e.get('minutes_from_now'),
                        "forecast": e.get('forecast'),
                        "previous": e.get('previous'),
                        "is_gold_critical": e.get('is_gold_critical', False),
                        "impact": e.get('impact', 'HIGH'),
                        "gold_bias": e.get('pre_release_gold_bias', 'NEUTRAL'),
                        "trade_direction": e.get('pre_release_trade_direction', 'HOLD'),
                        "expected_target": e.get('expected_target_note', ''),
                        "reasoning": e.get('pre_release_reasoning', ''),
                        "is_red_folder": e.get('is_red_folder', e.get('impact') == 'HIGH'),
                    }
                    for e in upcoming_filtered[:8]
                ],
                "recent_surprises": recent_surprises,
                "gold_news_bias": gold_bias,
                "total_upcoming_high": len(upcoming_filtered)
            }
        except Exception as e:
            log_error(f"Failed to build news context: {e}")
            return {
                "active_strategy": "NORMAL_TRADING",
                "news_blackout": False,
                "geopolitical_risk": {"score": 0.0, "status": "LOW", "description": str(e)},
                "error": str(e)
            }

    def _compute_overall_gold_bias(self, recent_surprises: list) -> str:
        """
        Computes the overall Gold bias from recent economic surprises.
        Returns: BULLISH, BEARISH, or NEUTRAL
        """
        if not recent_surprises:
            return "NEUTRAL"

        bullish_count = sum(1 for s in recent_surprises if s.get('gold_direction') == 'BULLISH')
        bearish_count = sum(1 for s in recent_surprises if s.get('gold_direction') == 'BEARISH')

        if bullish_count > bearish_count:
            return f"BULLISH ({bullish_count}/{len(recent_surprises)} surprises favor Gold)"
        elif bearish_count > bullish_count:
            return f"BEARISH ({bearish_count}/{len(recent_surprises)} surprises oppose Gold)"
        return "NEUTRAL"

    # ─────────────────────────────────────────────────────────────────────────
    # SECTION 4: GOLD NEWS & DXY DATA
    # ─────────────────────────────────────────────────────────────────────────

    def get_gold_news(self, hours_back=4) -> list:
        fmp_key = os.getenv("FMP_API_KEY")
        if fmp_key:
            try:
                # FMP General News API with forex/crypto/commodities relevance
                url = f"{config.FMP_GENERAL_NEWS_URL}?page=0&apikey={fmp_key}"
                response = requests.get(url, timeout=10)
                if response.status_code == 200:
                    articles = response.json()[:10]
                    news = []
                    for a in articles:
                        headline = a.get('title', '').lower()
                        # Filter to ensure relevance to gold/USD
                        if not any(kw in headline for kw in ["gold", "xau", "fed", "inflation", "dxy", "dollar", "rate"]):
                            continue
                            
                        sentiment = "NEUTRAL"
                        if any(kw in headline for kw in GOLD_BULLISH_KW):
                            sentiment = "BULLISH"
                        elif any(kw in headline for kw in GOLD_BEARISH_KW):
                            sentiment = "BEARISH"

                        source = a.get('site', 'Unknown')
                        impact = "HIGH" if source in {
                            "Reuters", "Bloomberg", "Financial Times",
                            "Wall Street Journal", "CNBC", "AP", "MarketWatch"
                        } else "MEDIUM"

                        news.append({
                            "time": a.get('publishedDate'),
                            "headline": a.get('title'),
                            "source": source,
                            "sentiment": sentiment,
                            "impact": impact
                        })
                    if news: return news
            except Exception as e:
                log_error(f"FMP news fetch failed: {e}")

        # Fallback to NewsAPI if FMP fails or lacks relevant news
        if self.news_api_key:
            try:
                url = (f"https://newsapi.org/v2/everything"
                       f"?q=gold OR XAU OR Federal Reserve OR DXY OR inflation"
                       f"&language=en&sortBy=publishedAt&apiKey={self.news_api_key}")
                response = requests.get(url, timeout=10)
                if response.status_code == 200:
                    articles = response.json().get('articles', [])[:10]
                    news = []
                    for a in articles:
                        headline = a.get('title', '').lower()
                        sentiment = "NEUTRAL"
                        if any(kw in headline for kw in GOLD_BULLISH_KW):
                            sentiment = "BULLISH"
                        elif any(kw in headline for kw in GOLD_BEARISH_KW):
                            sentiment = "BEARISH"

                        source = a.get('source', {}).get('name', 'Unknown')
                        impact = "HIGH" if source in {
                            "Reuters", "Bloomberg", "Financial Times",
                            "Wall Street Journal", "CNBC", "AP"
                        } else "MEDIUM"

                        news.append({
                            "time": a.get('publishedAt'),
                            "headline": a.get('title'),
                            "source": source,
                            "sentiment": sentiment,
                            "impact": impact
                        })
                    return news
            except Exception as e:
                log_error(f"Failed to fetch gold news: {e}")

        return self._get_yf_news()

    def _get_yf_news(self):
        try:
            log_info("Fetching news from Yahoo Finance fallback...")
            ticker = yf.Ticker("GC=F")
            news = ticker.news[:5]
            out = []
            for n in news:
                out.append({
                    "time": datetime.fromtimestamp(n.get('providerPublishTime', 0)).isoformat(),
                    "headline": n.get('title'),
                    "source": n.get('publisher'),
                    "sentiment": "NEUTRAL",
                    "impact": "MEDIUM"
                })
            return out
        except Exception:
            return []

    def get_dxy_data(self) -> dict:
        """
        Fetches DXY (US Dollar Index) data.
        Tries Yahoo Finance first, falls back to MT5 calculation.
        """
        # 1. Try Yahoo Finance (Primary)
        try:
            ticker = yf.Ticker("DX-Y.NYB")
            hist = ticker.history(period="5d", interval="1h")
            if not hist.empty and len(hist) >= 24:
                current_price = hist['Close'].iloc[-1]
                price_24h_ago = hist['Close'].iloc[-24]
                change = ((current_price - price_24h_ago) / price_24h_ago) * 100

                last_8 = hist['Close'].iloc[-8:].values
                trend = "NEUTRAL"
                if len(last_8) >= 8:
                    if last_8[-1] > last_8[0]: trend = "BULLISH"
                    elif last_8[-1] < last_8[0]: trend = "BEARISH"

                return {
                    "current_price": round(float(current_price), 2),
                    "change_24h_percent": round(float(change), 2),
                    "trend_h4": trend,
                    "gold_correlation": (
                        "BEARISH (DXY rising suppresses Gold)"
                        if trend == "BULLISH" else
                        "BULLISH (DXY falling supports Gold)"
                        if trend == "BEARISH" else
                        "NEUTRAL"
                    )
                }
        except Exception as e:
            log_warning(f"DXY: Yahoo Finance fetch failed: {e}")

        # 2. Fallback to MT5 calculation
        try:
            import MetaTrader5 as mt5
            import pandas as pd

            all_pairs = ["EURUSD", "USDJPY", "GBPUSD", "USDCAD", "USDSEK", "USDCHF"]
            available_pairs = []
            symbols = mt5.symbols_get()
            if symbols:
                symbol_names = [s.name for s in symbols]
                available_pairs = [p for p in all_pairs if p in symbol_names]

            if not available_pairs or "EURUSD" not in available_pairs:
                return {"current_price": 0, "change_24h_percent": 0, "trend_h4": "NEUTRAL",
                        "gold_correlation": "NEUTRAL"}

            dfs = []
            for pair in available_pairs:
                mt5.symbol_select(pair, True)
                rates = mt5.copy_rates_from_pos(pair, mt5.TIMEFRAME_H1, 0, 48)
                if rates is not None and len(rates) > 0:
                    df = pd.DataFrame(rates)
                    df['time'] = pd.to_datetime(df['time'], unit='s')
                    df = df[['time', 'close']].rename(columns={'close': pair})
                    dfs.append(df)

            if not dfs:
                return {"current_price": 0, "change_24h_percent": 0, "trend_h4": "NEUTRAL",
                        "gold_correlation": "NEUTRAL"}

            merged_df = dfs[0]
            for df in dfs[1:]:
                merged_df = pd.merge(merged_df, df, on='time', how='inner')

            if merged_df.empty or len(merged_df) < 24:
                return {"current_price": 0, "change_24h_percent": 0, "trend_h4": "NEUTRAL",
                        "gold_correlation": "NEUTRAL"}

            merged_df = merged_df.sort_values('time')

            eur = merged_df.get("EURUSD")
            jpy = merged_df.get("USDJPY")
            gbp = merged_df.get("GBPUSD")
            cad = merged_df.get("USDCAD")
            sek = merged_df.get("USDSEK", 10.5)
            chf = merged_df.get("USDCHF")

            if any(v is None for v in [eur, jpy, gbp, cad, chf]):
                return {"current_price": 0, "change_24h_percent": 0, "trend_h4": "NEUTRAL",
                        "gold_correlation": "NEUTRAL"}

            merged_df["dxy"] = (50.14348112 *
                                (eur ** -0.576) *
                                (jpy ** 0.136) *
                                (gbp ** -0.119) *
                                (cad ** 0.091) *
                                (sek ** 0.042) *
                                (chf ** 0.036))

            current_price = merged_df["dxy"].iloc[-1]
            price_24h_ago = merged_df["dxy"].iloc[-24]
            change = ((current_price - price_24h_ago) / price_24h_ago) * 100

            last_8 = merged_df["dxy"].iloc[-8:].values
            trend = "NEUTRAL"
            if len(last_8) >= 8:
                if last_8[-1] > last_8[0]: trend = "BULLISH"
                elif last_8[-1] < last_8[0]: trend = "BEARISH"

            return {
                "current_price": round(float(current_price), 2),
                "change_24h_percent": round(float(change), 2),
                "trend_h4": trend,
                "gold_correlation": (
                    "BEARISH (DXY rising suppresses Gold)"
                    if trend == "BULLISH" else
                    "BULLISH (DXY falling supports Gold)"
                    if trend == "BEARISH" else
                    "NEUTRAL"
                )
            }

        except Exception as e:
            log_error(f"Failed to calculate DXY: {e}")
            return {"current_price": 0, "change_24h_percent": 0, "trend_h4": "NEUTRAL",
                    "gold_correlation": "NEUTRAL"}
