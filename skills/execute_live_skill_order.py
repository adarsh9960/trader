"""
PRODUCTION live skill orders
============================
Entry rule (restored — skill-native):
  - ALL skills including asian FVG / tori / others: MARKET entry + skill SL/TP
  - limit@SL rewrite is OFF (it produced small wins / large SL losses)

Default stack = smc_liq_m1 only (ENABLE_OTHER_SKILLS=False).
Set ENABLE_OTHER_SKILLS=True to also scan research skills with MARKET entry.

  python C:\\trader\\skills\\execute_live_skill_order.py
"""
from __future__ import annotations

import importlib.util
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import MetaTrader5 as mt5
import pandas as pd

ROOT = Path(__file__).resolve().parent
SYMBOLS = ("XAUUSD", "GOLD", "XAUUSDm", "XAUUSD.a")
MAGIC = 880015
MIN_CONF_SMC = 82.0
MIN_CONF_OTHER = 75.0
RISK_PCT = 1.0
SMC_SKILL = "smc_liq_m1"
# OFF: do not rewrite asian/tori/other skills into limit@SL
LIMIT_AT_SL_ENABLE = False
LIMIT_SL_PAD_R = 1.0
# Production: keep other skills off until validated; True = market-scan them too
ENABLE_OTHER_SKILLS = False


def load_mod(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    m = importlib.util.module_from_spec(spec)
    sys.modules[name] = m
    spec.loader.exec_module(m)
    return m


def pull(sym, tf, n):
    r = mt5.copy_rates_from_pos(sym, tf, 0, n)
    d = pd.DataFrame(r)
    d["time"] = pd.to_datetime(d["time"], unit="s", utc=True)
    return d.set_index("time")


def uses_limit_at_sl(skill: str) -> bool:
    return LIMIT_AT_SL_ENABLE and skill != SMC_SKILL


def geometry_limit_at_sl(
    direction: str,
    market: float,
    skill_entry: float,
    skill_sl: float,
    skill_tp: float,
) -> Optional[Dict[str, float]]:
    """Limit entry at former SL/structure; new SL pad*R beyond; TP kept if valid."""
    if skill_entry <= 0 or skill_sl <= 0 or market <= 0:
        return None
    delta = market - skill_entry
    mkt_sl = skill_sl + delta
    mkt_tp = skill_tp + delta if skill_tp > 0 else 0.0
    mkt_entry = market

    if direction == "BUY":
        if mkt_sl >= mkt_entry:
            return None
        limit_px = mkt_sl
        orig_risk = mkt_entry - mkt_sl
        if orig_risk <= 0:
            return None
        new_sl = limit_px - LIMIT_SL_PAD_R * orig_risk
        new_tp = mkt_tp if mkt_tp > limit_px else limit_px + (limit_px - new_sl)
        if not (new_sl < limit_px < new_tp):
            return None
    elif direction == "SELL":
        if mkt_sl <= mkt_entry:
            return None
        limit_px = mkt_sl
        orig_risk = mkt_sl - mkt_entry
        if orig_risk <= 0:
            return None
        new_sl = limit_px + LIMIT_SL_PAD_R * orig_risk
        new_tp = mkt_tp if (mkt_tp > 0 and mkt_tp < limit_px) else limit_px - (new_sl - limit_px)
        if not (new_tp < limit_px < new_sl):
            return None
    else:
        return None

    risk = abs(limit_px - new_sl)
    reward = abs(new_tp - limit_px)
    if risk <= 0:
        return None
    return {
        "limit_price": round(limit_px, 2),
        "sl": round(new_sl, 2),
        "tp": round(new_tp, 2),
        "rr": reward / risk,
    }


def scan_smc(sym) -> List[Dict[str, Any]]:
    df5 = pull(sym, mt5.TIMEFRAME_M5, 400)
    df1 = pull(sym, mt5.TIMEFRAME_H1, 500)
    df4 = pull(sym, mt5.TIMEFRAME_H4, 200)
    path = ROOT / "smc-liquidity-m1-entry" / "smc_liquidity_m1_entry.py"
    mod = load_mod(path, "ex_smc_liq_m1")
    s = mod.run_setup(df1, df4, df5)
    print(
        f"  smc_liq_m1: {s.decision} conf={s.confidence} valid={s.valid} "
        f"SL={s.stop_loss} TP={s.take_profit_1}  [MARKET]"
    )
    if not (
        s.decision in ("BUY", "SELL")
        and s.valid
        and float(s.confidence) >= MIN_CONF_SMC
        and float(s.stop_loss) > 0
        and float(s.take_profit_1) > 0
    ):
        return []
    e, sl, tp = float(s.entry), float(s.stop_loss), float(s.take_profit_1)
    risk = abs(e - sl)
    if risk <= 0:
        return []
    if s.decision == "BUY":
        tp = e + 2.0 * risk
    else:
        tp = e - 2.0 * risk
    return [{
        "skill": SMC_SKILL,
        "direction": s.decision,
        "entry": e,
        "sl": sl,
        "tp": tp,
        "rr": 2.0,
        "confidence": float(s.confidence),
        "reasoning": str(s.reasoning),
        "entry_mode": "market",
    }]


def scan_other_skills(sym) -> List[Dict[str, Any]]:
    """Research skills: native MARKET entry + skill SL/TP (limit@SL OFF)."""
    if not ENABLE_OTHER_SKILLS:
        return []
    df5 = pull(sym, mt5.TIMEFRAME_M5, 400)
    df1 = pull(sym, mt5.TIMEFRAME_H1, 500)
    tick = mt5.symbol_info_tick(sym)
    market = float(tick.ask + tick.bid) / 2.0
    out: List[Dict[str, Any]] = []
    defs = [
        ("daily_sell_order", ROOT / "daily-sell-order" / "daily_sell_order.py", "m1_d1"),
        ("gold_asian_fvg", ROOT / "gold-asian-fvg-sniper" / "gold_asian_fvg_sniper.py", "m5"),
        ("tori_trendline", ROOT / "tori-trades-trendline-playbook" / "tori_trades_trendline_playbook.py", "h1"),
    ]
    for name, path, mode in defs:
        if not path.exists():
            continue
        try:
            mod = load_mod(path, f"ex_{name}")
            if not hasattr(mod, "run_setup"):
                continue
            if mode == "m5":
                setup = mod.run_setup(df5)
            elif mode == "h1":
                setup = mod.run_setup(df1)
            elif mode == "m1_d1":
                d1 = (
                    df1.resample("1D")
                    .agg({"open": "first", "high": "max", "low": "min", "close": "last"})
                    .dropna()
                    .tail(40)
                )
                setup = mod.run_setup(df5, d1)
            else:
                continue
            d = setup.decision if hasattr(setup, "decision") else None
            if d not in ("BUY", "SELL") or not getattr(setup, "valid", True):
                continue
            conf = float(getattr(setup, "confidence", 0))
            if conf < MIN_CONF_OTHER:
                continue
            se = float(setup.entry)
            ssl = float(setup.stop_loss)
            stp = float(setup.take_profit_1)
            # Shift geometry to live market (same as multi-skill market path)
            delta = market - se
            entry = market
            sl = ssl + delta
            tp = stp + delta
            if d == "BUY" and not (sl < entry < tp):
                risk = abs(entry - sl)
                if risk <= 0 or sl >= entry:
                    print(f"  {name}: setup but SL/TP geometry invalid — skip")
                    continue
                if tp <= entry:
                    tp = entry + 2.0 * risk
            if d == "SELL" and not (tp < entry < sl):
                risk = abs(sl - entry)
                if risk <= 0 or sl <= entry:
                    print(f"  {name}: setup but SL/TP geometry invalid — skip")
                    continue
                if tp >= entry:
                    tp = entry - 2.0 * risk
            risk = abs(entry - sl)
            reward = abs(tp - entry)
            rr = reward / risk if risk else 0
            if uses_limit_at_sl(name):
                geo = geometry_limit_at_sl(d, market, se, ssl, stp)
                if geo is None:
                    print(f"  {name}: setup but limit@SL geometry invalid — skip")
                    continue
                print(
                    f"  {name}: {d} conf={conf} LIMIT@{geo['limit_price']} "
                    f"SL={geo['sl']} TP={geo['tp']} RR=1:{geo['rr']:.1f}"
                )
                out.append({
                    "skill": name,
                    "direction": d,
                    "entry": geo["limit_price"],
                    "sl": geo["sl"],
                    "tp": geo["tp"],
                    "rr": geo["rr"],
                    "confidence": conf,
                    "reasoning": str(getattr(setup, "reasoning", "")),
                    "entry_mode": "limit_at_sl",
                })
            else:
                print(
                    f"  {name}: {d} conf={conf} MARKET@{entry:.2f} "
                    f"SL={sl:.2f} TP={tp:.2f} RR=1:{rr:.1f}"
                )
                out.append({
                    "skill": name,
                    "direction": d,
                    "entry": round(entry, 2),
                    "sl": round(sl, 2),
                    "tp": round(tp, 2),
                    "rr": rr,
                    "confidence": conf,
                    "reasoning": str(getattr(setup, "reasoning", "")),
                    "entry_mode": "market",
                })
        except Exception as e:
            print(f"  {name}: error {e}")
    return out


def point_value(si) -> float:
    if si.trade_tick_size and si.trade_tick_value:
        raw_pv = float(si.trade_tick_value / si.trade_tick_size)
        if 80.0 <= raw_pv <= 120.0:
            return raw_pv
        if 8.0 <= raw_pv <= 12.0:
            return raw_pv * 10.0
    return 100.0


def send_market(sym, direction: str, risk_dist: float, lots: float, comment: str):
    tick = mt5.symbol_info_tick(sym)
    if direction == "BUY":
        entry = tick.ask
        sl = round(entry - risk_dist, 2)
        tp = round(entry + 2.0 * risk_dist, 2)
        order_type = mt5.ORDER_TYPE_BUY
    else:
        entry = tick.bid
        sl = round(entry + risk_dist, 2)
        tp = round(entry - 2.0 * risk_dist, 2)
        order_type = mt5.ORDER_TYPE_SELL
    req = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": sym,
        "volume": lots,
        "type": order_type,
        "price": entry,
        "sl": sl,
        "tp": tp,
        "deviation": 30,
        "magic": MAGIC,
        "comment": comment[:31],
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": mt5.ORDER_FILLING_IOC,
    }
    print(f"Sending MARKET {direction} lots={lots} entry≈{entry} SL={sl} TP={tp}")
    res = mt5.order_send(req)
    if res is None:
        print("order_send failed", mt5.last_error())
        return None
    print(f"retcode={res.retcode} comment={res.comment} order={res.order}")
    if res.retcode != mt5.TRADE_RETCODE_DONE:
        req["type_filling"] = mt5.ORDER_FILLING_FOK
        res2 = mt5.order_send(req)
        print("retry FOK", None if res2 is None else (res2.retcode, res2.comment))
        return res2 or res
    return res


def send_limit(sym, direction: str, limit_price: float, sl: float, tp: float, lots: float, comment: str):
    """Pending limit at structure (former SL level)."""
    if direction == "BUY":
        order_type = mt5.ORDER_TYPE_BUY_LIMIT
    else:
        order_type = mt5.ORDER_TYPE_SELL_LIMIT
    req = {
        "action": mt5.TRADE_ACTION_PENDING,
        "symbol": sym,
        "volume": lots,
        "type": order_type,
        "price": limit_price,
        "sl": sl,
        "tp": tp,
        "deviation": 30,
        "magic": MAGIC,
        "comment": comment[:31],
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": mt5.ORDER_FILLING_RETURN,
    }
    print(
        f"Sending LIMIT {direction} lots={lots} @ {limit_price} "
        f"(structure/old-SL) SL={sl} TP={tp}"
    )
    res = mt5.order_send(req)
    if res is None:
        print("order_send failed", mt5.last_error())
        return None
    print(f"retcode={res.retcode} comment={res.comment} order={res.order}")
    return res


def main():
    if not mt5.initialize():
        print("MT5 init failed", mt5.last_error())
        sys.exit(1)

    sym = None
    for s in SYMBOLS:
        if mt5.symbol_info(s):
            sym = s
            break
    if not sym:
        print("No gold symbol")
        mt5.shutdown()
        sys.exit(1)
    mt5.symbol_select(sym, True)

    ai = mt5.account_info()
    term = mt5.terminal_info()
    tick = mt5.symbol_info_tick(sym)
    si = mt5.symbol_info(sym)
    print("=" * 60)
    print("PRODUCTION LIVE")
    print(f"  all skills     → MARKET + skill SL/TP  (limit@SL={LIMIT_AT_SL_ENABLE})")
    print(f"  other skills   → enable={ENABLE_OTHER_SKILLS}")
    print("=" * 60)
    print(f"Account {ai.login} bal=${ai.balance} | AutoTrading={term.trade_allowed}")
    print(f"{sym} bid={tick.bid} ask={tick.ask}")

    if mt5.positions_get(symbol=sym):
        print("Already have open position — not stacking.")
        for p in mt5.positions_get(symbol=sym):
            print(f"  ticket={p.ticket} type={p.type} lots={p.volume} open={p.price_open} sl={p.sl} tp={p.tp}")
        mt5.shutdown()
        return

    # existing pending from us
    orders = mt5.orders_get(symbol=sym) or []
    ours = [o for o in orders if o.magic == MAGIC]
    if ours:
        print(f"Already have {len(ours)} pending MAGIC={MAGIC} — not stacking.")
        for o in ours:
            print(f"  order={o.ticket} type={o.type} price={o.price_open} sl={o.sl} tp={o.tp}")
        mt5.shutdown()
        return

    print("Scanning smc_liq_m1...")
    sigs = scan_smc(sym)
    if ENABLE_OTHER_SKILLS:
        print("Scanning other skills (MARKET entry)...")
        sigs.extend(scan_other_skills(sym))

    if not sigs:
        print("No A+ setup — HOLD. No order.")
        mt5.shutdown()
        return

    sigs.sort(key=lambda x: x["confidence"], reverse=True)
    best = sigs[0]
    print("BEST:", json.dumps({k: best[k] for k in best if k != "reasoning"}, indent=2))
    print("Reason:", best.get("reasoning", "")[:280])

    pv = point_value(si)
    risk_money = ai.balance * (RISK_PCT / 100.0)

    if best.get("entry_mode") == "limit_at_sl" or uses_limit_at_sl(best["skill"]):
        # Pending limit at structure
        limit_px = float(best["entry"])
        sl = float(best["sl"])
        tp = float(best["tp"])
        risk_dist = abs(limit_px - sl)
        if risk_dist <= 0:
            print("Invalid limit geometry")
            mt5.shutdown()
            return
        lots = risk_money / max(risk_dist * pv, 1e-9)
        lots = max(float(si.volume_min or 0.01), min(1.0, round(lots, 2)))
        if risk_dist * lots * pv > ai.balance * 0.35:
            print("Risk too large — skip.")
            mt5.shutdown()
            return
        res = send_limit(
            sym,
            best["direction"],
            limit_px,
            sl,
            tp,
            lots,
            f"{best['skill']}_lim"[:31],
        )
    else:
        # SMC market
        risk_dist = abs(best["entry"] - best["sl"])
        if risk_dist <= 0:
            print("Invalid market geometry")
            mt5.shutdown()
            return
        lots = risk_money / max(risk_dist * pv, 1e-9)
        lots = max(float(si.volume_min or 0.01), min(1.0, round(lots, 2)))
        if risk_dist * lots * pv > ai.balance * 0.35:
            print("Risk too large — skip.")
            mt5.shutdown()
            return
        res = send_market(
            sym,
            best["direction"],
            risk_dist,
            lots,
            f"{best['skill']}_mkt"[:31],
        )

    out = ROOT / "last_elite_live_order.json"
    out.write_text(
        json.dumps(
            {
                "at": datetime.now(timezone.utc).isoformat(),
                "stack": "market entry all skills (limit@SL off)",
                "enable_other_skills": ENABLE_OTHER_SKILLS,
                "best": best,
                "result": None
                if res is None
                else {"retcode": res.retcode, "comment": getattr(res, "comment", "")},
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print("Saved", out)
    mt5.shutdown()


if __name__ == "__main__":
    main()
