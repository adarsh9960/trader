"""
Market Briefing — S/R zones, next buy/sell levels, upcoming news.
Works while market is closed (uses last available MT5 bars).
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import config
from core.session_manager import SessionManager
from utils.logger import log_error, log_warning


def _f(price: Optional[float], digits: int = 2) -> str:
    if price is None:
        return "—"
    try:
        return f"{float(price):,.{digits}f}"
    except Exception:
        return "—"


def _cluster_levels(
    levels: List[Dict[str, Any]], price: float, tol: float
) -> List[Dict[str, Any]]:
    """Merge nearby levels into zones (mid / lo / hi)."""
    if not levels:
        return []
    sorted_lv = sorted(levels, key=lambda x: x["price"])
    clusters: List[Dict[str, Any]] = []
    cur = [sorted_lv[0]]
    for lv in sorted_lv[1:]:
        if abs(lv["price"] - cur[-1]["price"]) <= tol:
            cur.append(lv)
        else:
            prices = [c["price"] for c in cur]
            labels = sorted({c["label"] for c in cur})
            clusters.append(
                {
                    "mid": round(sum(prices) / len(prices), 2),
                    "lo": round(min(prices), 2),
                    "hi": round(max(prices), 2),
                    "labels": labels,
                    "sources": cur[:],
                }
            )
            cur = [lv]
    prices = [c["price"] for c in cur]
    labels = sorted({c["label"] for c in cur})
    clusters.append(
        {
            "mid": round(sum(prices) / len(prices), 2),
            "lo": round(min(prices), 2),
            "hi": round(max(prices), 2),
            "labels": labels,
            "sources": cur[:],
        }
    )
    return clusters


def _pivots_from_df(df, strength: int = 3, max_n: int = 12) -> Tuple[List[float], List[float]]:
    if df is None or len(df) < strength * 2 + 3:
        return [], []
    highs, lows = [], []
    hi = df["high"].values
    lo = df["low"].values
    n = len(df)
    for i in range(strength, n - strength):
        window_h = hi[i - strength : i + strength + 1]
        window_l = lo[i - strength : i + strength + 1]
        if hi[i] >= window_h.max() and hi[i] == window_h.max():
            highs.append(float(hi[i]))
        if lo[i] <= window_l.min() and lo[i] == window_l.min():
            lows.append(float(lo[i]))
    return highs[-max_n:], lows[-max_n:]


def compute_sr_levels(
    price_data: dict,
    current_price: float,
    atr: float = 5.0,
) -> Dict[str, Any]:
    """
    Build support / resistance zones and next buy / sell levels from
    H1 + H4 + Daily pivots, PDH/PDL, and recent structure.
    """
    raw: List[Dict[str, Any]] = []
    df_h1 = price_data.get("h1")
    df_h4 = price_data.get("h4")
    df_d = price_data.get("daily")

    # Daily PDH / PDL / current day range
    if df_d is not None and len(df_d) >= 2:
        pdh = float(df_d["high"].iloc[-2])
        pdl = float(df_d["low"].iloc[-2])
        raw.append({"price": pdh, "label": "PDH", "side": "R"})
        raw.append({"price": pdl, "label": "PDL", "side": "S"})
        # Today high/low so far
        raw.append({"price": float(df_d["high"].iloc[-1]), "label": "Day High", "side": "R"})
        raw.append({"price": float(df_d["low"].iloc[-1]), "label": "Day Low", "side": "S"})

    # H4 pivots
    h4_hi, h4_lo = _pivots_from_df(df_h4, strength=2, max_n=8)
    for p in h4_hi:
        raw.append({"price": p, "label": "H4 swing high", "side": "R"})
    for p in h4_lo:
        raw.append({"price": p, "label": "H4 swing low", "side": "S"})

    # H1 pivots
    h1_hi, h1_lo = _pivots_from_df(df_h1, strength=3, max_n=10)
    for p in h1_hi:
        raw.append({"price": p, "label": "H1 swing high", "side": "R"})
    for p in h1_lo:
        raw.append({"price": p, "label": "H1 swing low", "side": "S"})

    # H4 range mid / fib-ish anchors
    if df_h4 is not None and len(df_h4) >= 20:
        swing_h = float(df_h4["high"].iloc[-40:].max()) if len(df_h4) >= 40 else float(df_h4["high"].max())
        swing_l = float(df_h4["low"].iloc[-40:].min()) if len(df_h4) >= 40 else float(df_h4["low"].min())
        mid = (swing_h + swing_l) / 2.0
        raw.append({"price": swing_h, "label": "H4 range high", "side": "R"})
        raw.append({"price": swing_l, "label": "H4 range low", "side": "S"})
        raw.append({"price": mid, "label": "H4 mid", "side": "S" if current_price > mid else "R"})
        # Classic fibs from range
        for r, name in ((0.382, "Fib 38.2"), (0.5, "Fib 50"), (0.618, "Fib 61.8")):
            lv = swing_h - r * (swing_h - swing_l)
            side = "S" if lv < current_price else "R"
            raw.append({"price": float(lv), "label": name, "side": side})

    # Deduplicate near-identical prices
    tol = max(0.8, atr * 0.15)
    unique: List[Dict[str, Any]] = []
    for lv in sorted(raw, key=lambda x: x["price"]):
        if unique and abs(lv["price"] - unique[-1]["price"]) < 0.3:
            # keep stronger label preference (PDH/PDL first)
            if lv["label"] in ("PDH", "PDL") and unique[-1]["label"] not in ("PDH", "PDL"):
                unique[-1] = lv
            continue
        unique.append(lv)

    supports = [u for u in unique if u["price"] < current_price - 0.1]
    resistances = [u for u in unique if u["price"] > current_price + 0.1]

    support_zones = _cluster_levels(supports, current_price, tol)
    resist_zones = _cluster_levels(resistances, current_price, tol)

    # Nearest zones
    support_zones = sorted(support_zones, key=lambda z: z["mid"], reverse=True)
    resist_zones = sorted(resist_zones, key=lambda z: z["mid"])

    next_buy = support_zones[0] if support_zones else None
    next_sell = resist_zones[0] if resist_zones else None

    # Fallback: ATR-based if no pivots
    if next_buy is None:
        lv = round(current_price - 1.5 * atr, 2)
        next_buy = {"mid": lv, "lo": round(lv - atr * 0.3, 2), "hi": round(lv + atr * 0.2, 2), "labels": ["ATR support est."]}
    if next_sell is None:
        lv = round(current_price + 1.5 * atr, 2)
        next_sell = {"mid": lv, "lo": round(lv - atr * 0.2, 2), "hi": round(lv + atr * 0.3, 2), "labels": ["ATR resist est."]}

    return {
        "price": round(current_price, 2),
        "atr": round(atr, 2),
        "support_zones": support_zones[:5],
        "resistance_zones": resist_zones[:5],
        "next_buy_level": next_buy,
        "next_sell_level": next_sell,
    }


def _format_zone(z: Optional[dict]) -> str:
    if not z:
        return "—"
    lo, hi, mid = z.get("lo"), z.get("hi"), z.get("mid")
    labels = ", ".join(z.get("labels") or [])[:60]
    if lo is not None and hi is not None and abs(hi - lo) >= 0.5:
        zone = f"{_f(lo)} – {_f(hi)}"
    else:
        zone = _f(mid)
    if labels:
        return f"{zone} <i>({labels})</i>"
    return zone


def format_upcoming_news_html(events: List[dict], hours: int = 5) -> str:
    if not events:
        return f"No major events in the next {hours}h."
    lines = []
    for e in events[:12]:
        mins = e.get("minutes_from_now")
        if mins is None or mins < 0:
            continue
        impact = str(e.get("impact", "")).upper()
        flag = "🔴" if impact == "HIGH" else ("🟠" if impact == "MEDIUM" else "⚪")
        name = e.get("event_name") or e.get("event") or "Event"
        ccy = e.get("currency", "")
        tstr = e.get("time_utc") or e.get("time") or ""
        try:
            # show HH:MM UTC
            if "T" in str(tstr):
                dt = datetime.fromisoformat(str(tstr).replace("Z", "+00:00"))
                t_disp = dt.astimezone(timezone.utc).strftime("%H:%M UTC")
            else:
                t_disp = str(tstr)[:16]
        except Exception:
            t_disp = str(tstr)[:16]
        hrs = int(mins // 60)
        mleft = int(mins % 60)
        eta = f"in {hrs}h {mleft}m" if hrs else f"in {mleft}m"
        lines.append(f"{flag} <b>{t_disp}</b> {ccy} — {name} ({eta})")
    return "\n".join(lines) if lines else f"No major events in the next {hours}h."


def format_briefing_html(
    levels: Dict[str, Any],
    news_events: List[dict],
    market_open: bool,
    next_open_utc: str = "",
    hours_news: int = 5,
    symbol: str = "XAUUSD",
) -> str:
    buy = levels.get("next_buy_level")
    sell = levels.get("next_sell_level")
    supports = levels.get("support_zones") or []
    resists = levels.get("resistance_zones") or []

    status = "🟢 OPEN" if market_open else f"⏸ CLOSED (opens {next_open_utc})"
    lines = [
        f"📊 <b>{symbol} MARKET BRIEFING</b>",
        f"Status: {status}",
        f"Price: <b>{_f(levels.get('price'))}</b>  ·  ATR≈{_f(levels.get('atr'))}",
        "",
        "🛡 <b>SUPPORT ZONES</b> (below price)",
    ]
    if supports:
        for i, z in enumerate(supports[:4], 1):
            lines.append(f"  {i}. {_format_zone(z)}")
    else:
        lines.append("  — none mapped")

    lines += ["", "🧱 <b>RESISTANCE ZONES</b> (above price)"]
    if resists:
        for i, z in enumerate(resists[:4], 1):
            lines.append(f"  {i}. {_format_zone(z)}")
    else:
        lines.append("  — none mapped")

    lines += [
        "",
        f"🟢 <b>NEXT BUY LEVEL</b>: {_format_zone(buy)}",
        f"🔴 <b>NEXT SELL LEVEL</b>: {_format_zone(sell)}",
        "",
        f"📰 <b>UPCOMING NEWS (next {hours_news}h)</b>",
        format_upcoming_news_html(news_events, hours_news),
    ]
    if not market_open:
        lines += [
            "",
            "<i>Market closed — levels from last session bars. "
            "Live scanning resumes at open.</i>",
        ]
    return "\n".join(lines)


def build_market_briefing(
    mt5_connector,
    news_fetcher,
    indicator_engine=None,
    symbol: Optional[str] = None,
    hours_news: int = 5,
) -> Dict[str, Any]:
    """
    Full briefing dict + HTML for Telegram.
    Safe to call when market is closed.
    """
    symbol = symbol or getattr(config, "MT5_SYMBOL", "XAUUSD")
    session = SessionManager()
    mstat = session.market_status()

    price = None
    atr = 5.0
    levels: Dict[str, Any] = {
        "price": None,
        "atr": atr,
        "support_zones": [],
        "resistance_zones": [],
        "next_buy_level": None,
        "next_sell_level": None,
    }

    try:
        # Prefer last known tick; if closed, use last H1 close
        tick = None
        try:
            tick = mt5_connector.get_current_price(symbol)
        except Exception:
            tick = None

        price_data = mt5_connector.get_all_timeframe_data(symbol) or {}
        df_h1 = price_data.get("h1")

        if tick and tick.get("bid"):
            price = float(tick["bid"])
        elif df_h1 is not None and len(df_h1) > 0:
            price = float(df_h1["close"].iloc[-1])

        # ATR from indicator engine or simple H1 range
        if indicator_engine is not None and price_data:
            try:
                inds = indicator_engine.calculate_all(
                    price_data.get("m1"),
                    price_data.get("m5"),
                    price_data.get("m10"),
                    price_data.get("m15"),
                    price_data.get("m30"),
                    price_data.get("h1"),
                    price_data.get("h4"),
                    price_data.get("daily"),
                    symbol=symbol,
                )
                atr = float(inds.get("atr_14_h1") or inds.get("atr_14_m15") or atr)
            except Exception as e:
                log_warning(f"Briefing ATR fallback: {e}")
        if (atr is None or atr <= 0) and df_h1 is not None and len(df_h1) >= 15:
            atr = float((df_h1["high"] - df_h1["low"]).tail(14).mean()) or 5.0

        if price is not None:
            levels = compute_sr_levels(price_data, price, atr=atr)
    except Exception as e:
        log_error(f"build_market_briefing levels failed: {e}")

    # Upcoming news (future only, within window)
    news_events: List[dict] = []
    try:
        raw = news_fetcher.get_upcoming_events(hours_ahead=hours_news) or []
        for e in raw:
            mins = e.get("minutes_from_now")
            if mins is None:
                continue
            if 0 <= float(mins) <= hours_news * 60:
                news_events.append(e)
    except Exception as e:
        log_error(f"build_market_briefing news failed: {e}")

    html = format_briefing_html(
        levels,
        news_events,
        market_open=bool(mstat.get("open")),
        next_open_utc=str(mstat.get("next_open_utc") or ""),
        hours_news=hours_news,
        symbol=symbol,
    )

    return {
        "levels": levels,
        "news": news_events,
        "market_status": mstat,
        "html": html,
        "symbol": symbol,
        "context": {
            "market_open": bool(mstat.get("open")),
            "next_open_utc": mstat.get("next_open_utc"),
            "price": levels.get("price"),
            "support_zones": levels.get("support_zones"),
            "resistance_zones": levels.get("resistance_zones"),
            "next_buy_level": levels.get("next_buy_level"),
            "next_sell_level": levels.get("next_sell_level"),
            f"upcoming_news_{hours_news}h": [
                {
                    "time": e.get("time_utc") or e.get("time"),
                    "event": e.get("event_name") or e.get("event"),
                    "currency": e.get("currency"),
                    "impact": e.get("impact"),
                    "minutes_from_now": e.get("minutes_from_now"),
                }
                for e in news_events[:12]
            ],
        },
    }
