"""
World Monitor API client (https://www.worldmonitor.app/docs/documentation).

Integrates economic calendar, gold intelligence, and finance/commodity news digests.
Requires WORLDMONITOR_API_KEY (wm_...) for server-to-server access. When the key is
missing or the API is unreachable, callers should fall back to local sources
(Forex Factory, GDELT, Google News RSS).
"""

from __future__ import annotations

import os
import time
from typing import Any, Optional

import requests

import config
from utils.logger import log_info, log_warning


class WorldMonitorClient:
    """Thin REST client for World Monitor public API surfaces used by AURUM."""

    BASE_URL = "https://api.worldmonitor.app"

    def __init__(self, api_key: Optional[str] = None):
        self.api_key = (
            api_key
            or getattr(config, "WORLDMONITOR_API_KEY", "")
            or os.getenv("WORLDMONITOR_API_KEY", "")
            or os.getenv("WM_KEY", "")
        ).strip()
        self.enabled = bool(self.api_key)
        self._cache: dict[str, tuple[float, Any]] = {}
        self._cache_ttl = getattr(config, "WORLDMONITOR_CACHE_TTL_SEC", 300)
        self._fail_until = 0.0
        self._fail_backoff = 300  # 5 min after hard failures / CF blocks

        if self.enabled:
            log_info("WorldMonitor client enabled (API key present).")
        else:
            log_info(
                "WorldMonitor client disabled (set WORLDMONITOR_API_KEY in .env). "
                "Using Forex Factory / GDELT fallbacks."
            )

    def _headers(self) -> dict:
        h = {
            "User-Agent": "AURUM-GoldTrader/1.0 (+https://github.com/local)",
            "Accept": "application/json",
        }
        if self.api_key:
            h["X-WorldMonitor-Key"] = self.api_key
            h["X-Api-Key"] = self.api_key
        return h

    def _get_cached(self, key: str):
        hit = self._cache.get(key)
        if not hit:
            return None
        ts, data = hit
        if time.time() - ts < self._cache_ttl:
            return data
        return None

    def _set_cache(self, key: str, data: Any):
        self._cache[key] = (time.time(), data)

    def _get(self, path: str, params: Optional[dict] = None, cache_key: Optional[str] = None) -> Optional[dict]:
        if not self.enabled:
            return None
        if time.time() < self._fail_until:
            return self._get_cached(cache_key or path)

        ck = cache_key or path
        cached = self._get_cached(ck)
        if cached is not None:
            return cached

        url = f"{self.BASE_URL}{path}"
        try:
            res = requests.get(url, headers=self._headers(), params=params or {}, timeout=12)
            if res.status_code == 200:
                # Cloudflare HTML block can still return 200 in edge cases — require JSON
                ctype = res.headers.get("Content-Type", "")
                if "json" not in ctype and not res.text.strip().startswith("{"):
                    raise ValueError(f"Non-JSON response from WorldMonitor ({res.status_code})")
                data = res.json()
                self._set_cache(ck, data)
                return data
            if res.status_code in (401, 403, 429):
                log_warning(f"WorldMonitor {path} -> HTTP {res.status_code}; backing off {self._fail_backoff}s")
                self._fail_until = time.time() + self._fail_backoff
            else:
                log_warning(f"WorldMonitor {path} -> HTTP {res.status_code}")
            return None
        except Exception as e:
            log_warning(f"WorldMonitor request failed ({path}): {e}")
            self._fail_until = time.time() + min(self._fail_backoff, 120)
            return None

    # ── Economic calendar ──────────────────────────────────────────────────

    def get_economic_calendar(self) -> list[dict]:
        """
        GET /api/economic/v1/get-economic-calendar
        Returns normalized event dicts compatible with NewsFetcher.
        """
        data = self._get(
            "/api/economic/v1/get-economic-calendar",
            cache_key="econ_calendar",
        )
        if not data or data.get("unavailable"):
            return []

        events = []
        for item in data.get("events") or []:
            try:
                country = (item.get("country") or "").upper()
                # Map common country codes to FX currency
                currency = self._country_to_currency(country)
                impact = str(item.get("impact") or "MEDIUM").upper()
                if impact in ("RED", "3", "HIGH"):
                    impact = "HIGH"
                elif impact in ("ORANGE", "2", "MEDIUM", "MED"):
                    impact = "MEDIUM"
                else:
                    impact = "LOW"

                events.append({
                    "time_utc": item.get("date") or item.get("time") or "",
                    "event_name": f"[{currency}] {item.get('event') or item.get('title') or 'Event'}",
                    "currency": currency,
                    "impact": impact,
                    "forecast": item.get("estimate") or item.get("forecast") or "N/A",
                    "previous": item.get("previous") or "N/A",
                    "actual": item.get("actual"),
                    "source": "WorldMonitor",
                    "unit": item.get("unit") or "",
                    "raw_event": item.get("event") or item.get("title") or "",
                })
            except Exception:
                continue
        return events

    @staticmethod
    def _country_to_currency(country: str) -> str:
        mapping = {
            "US": "USD", "USA": "USD", "UNITED STATES": "USD",
            "EU": "EUR", "EMU": "EUR", "EUR": "EUR", "EUROZONE": "EUR",
            "GB": "GBP", "UK": "GBP", "GBP": "GBP",
            "JP": "JPY", "JPN": "JPY", "JPY": "JPY",
            "CA": "CAD", "CAN": "CAD", "CAD": "CAD",
            "AU": "AUD", "AUS": "AUD", "AUD": "AUD",
            "NZ": "NZD", "NZD": "NZD",
            "CH": "CHF", "CHE": "CHF", "CHF": "CHF",
            "CN": "CNY", "CHN": "CNY", "CNY": "CNY",
        }
        return mapping.get(country.upper(), country.upper()[:3] if country else "USD")

    # ── Gold intelligence ──────────────────────────────────────────────────

    def get_gold_intelligence(self) -> dict:
        """GET /api/market/v1/get-gold-intelligence"""
        data = self._get("/api/market/v1/get-gold-intelligence", cache_key="gold_intel")
        if not data or data.get("unavailable"):
            return {}
        return data

    def summarize_gold_intelligence(self, data: Optional[dict] = None) -> dict:
        """Compact gold bias package for AI / Telegram."""
        d = data if data is not None else self.get_gold_intelligence()
        if not d:
            return {"available": False}

        change = d.get("goldChangePct")
        drivers = d.get("drivers") or []
        etf = d.get("etfFlows") or {}
        cot = d.get("cot") or {}
        mm = cot.get("managedMoney") or {}

        bias = "NEUTRAL"
        reasons = []
        try:
            if change is not None:
                if float(change) > 0.15:
                    bias = "BULLISH"
                    reasons.append(f"Gold +{float(change):.2f}% on session")
                elif float(change) < -0.15:
                    bias = "BEARISH"
                    reasons.append(f"Gold {float(change):.2f}% on session")
        except (TypeError, ValueError):
            pass

        try:
            w1 = etf.get("changeW1Tonnes")
            if w1 is not None:
                if float(w1) > 0:
                    if bias != "BEARISH":
                        bias = "BULLISH"
                    reasons.append(f"ETF inflows W1: +{float(w1):.1f}t")
                elif float(w1) < 0:
                    if bias != "BULLISH":
                        bias = "BEARISH"
                    reasons.append(f"ETF outflows W1: {float(w1):.1f}t")
        except (TypeError, ValueError):
            pass

        try:
            net = mm.get("netPct")
            if net is not None and float(net) > 0:
                reasons.append(f"CFTC managed-money net long {float(net):.1f}%")
            elif net is not None and float(net) < 0:
                reasons.append(f"CFTC managed-money net short {abs(float(net)):.1f}%")
        except (TypeError, ValueError):
            pass

        for drv in drivers[:3]:
            label = drv.get("label") or drv.get("symbol") or "driver"
            cp = drv.get("changePct")
            if cp is not None:
                reasons.append(f"{label}: {float(cp):+.2f}%")

        return {
            "available": True,
            "gold_price": d.get("goldPrice"),
            "gold_change_pct": change,
            "gold_bias": bias,
            "reasons": reasons,
            "etf_flows": etf,
            "cot_net_pct": mm.get("netPct"),
            "updated_at": d.get("updatedAt"),
        }

    # ── News digests ───────────────────────────────────────────────────────

    def list_feed_digest(self, variant: str = "finance") -> dict:
        """GET /api/news/v1/list-feed-digest?variant=finance|commodity|full"""
        return self._get(
            "/api/news/v1/list-feed-digest",
            params={"variant": variant, "lang": "en"},
            cache_key=f"feed_digest_{variant}",
        ) or {}

    def extract_headlines(self, digest: Optional[dict] = None, limit: int = 10) -> list[dict]:
        """Flatten digest categories into headline list sorted by importance."""
        d = digest if digest is not None else self.list_feed_digest("finance")
        if not d:
            return []

        items = []
        categories = d.get("categories") or {}
        for cat_name, bucket in categories.items():
            for it in (bucket or {}).get("items") or []:
                title = it.get("title") or ""
                if not title:
                    continue
                items.append({
                    "headline": title,
                    "source": it.get("source") or "WorldMonitor",
                    "url": it.get("link") or "",
                    "time": it.get("publishedAt"),
                    "importance": it.get("importanceScore") or 0,
                    "is_alert": bool(it.get("isAlert")),
                    "snippet": (it.get("snippet") or "")[:300],
                    "category": cat_name,
                    "source_type": "WorldMonitor",
                    "threat": (it.get("threat") or {}).get("level"),
                })

        items.sort(key=lambda x: x.get("importance", 0), reverse=True)
        return items[:limit]

    def get_intelligence_bundle(self) -> dict:
        """One-shot bundle used by NewsFetcher for AI context."""
        if not self.enabled:
            return {"enabled": False}

        gold = self.summarize_gold_intelligence()
        finance_headlines = self.extract_headlines(self.list_feed_digest("finance"), 8)
        commodity_headlines = self.extract_headlines(self.list_feed_digest("commodity"), 5)
        calendar = self.get_economic_calendar()

        return {
            "enabled": True,
            "gold_intelligence": gold,
            "finance_headlines": finance_headlines,
            "commodity_headlines": commodity_headlines,
            "calendar_events": calendar,
            "headline_count": len(finance_headlines) + len(commodity_headlines),
        }
