---
name: gold-15m-choch-entry
description: "XAUUSD gold strategy on 15-minute chart using CHoCH (Change of Character) entry model."
source_video: "https://www.youtube.com/shorts/sK-_6uIGMck"
---

# GOLD 15M · CHoCH Entry Model

Source short: **GOLD 15M Trading Strategy Explained - Trading Gold on the 15 minute timeframe with CHoCH entry model**  
URL: https://www.youtube.com/shorts/sK-_6uIGMck

## What this strategy is

Trade **XAUUSD on the 15-minute chart** with a pure **SMC CHoCH entry model**:

1. Map **market structure** on M15 (swings → HH/HL or LH/LL).
2. Wait for **CHoCH** — body **close** breaks the last protective swing (not wick-only).
3. After CHoCH, price often **pulls back** into a POI (Order Block / FVG / small internal zone).
4. Enter **in the new direction** at the POI (or market if already confirming and still near the zone).
5. **SL** beyond the CHoCH extreme (the swing that defined the trap).
6. **TP** at next external structure / opposing swing / liquidity. Min R:R **1:2**.

Optional: H1 bias filter — prefer CHoCH **with** higher-timeframe direction.

## Bullish CHoCH (BUY model)

| Step | Rule |
|------|------|
| Prior context | Price was making LH/LL (bearish / sell-side structure) **or** a clear down leg |
| Trigger | M15 **closes above** the last meaningful **lower high** (or recent swing high that protected the down move) |
| Entry | Pullback into **bullish OB / FVG** created by the displacement up; or close-reclaim if still near |
| Stop | Below the **swing low** that formed just before/at the CHoCH (extreme of the leg) |
| Target | Prior swing high / equal highs / next resistance leg (TP1 1:2, TP2 structure) |

## Bearish CHoCH (SELL model)

| Step | Rule |
|------|------|
| Prior context | Price was making HH/HL (bullish structure) **or** a clear up leg |
| Trigger | M15 **closes below** the last meaningful **higher low** (protective swing) |
| Entry | Pullback into **bearish OB / FVG** from the displacement down |
| Stop | Above the **swing high** that formed just before/at the CHoCH |
| Target | Prior swing low / equal lows / next support (TP1 1:2, TP2 structure) |

## Hard filters

- **Body close** required for CHoCH (Guardeer/SMC rule). Wick through alone = not valid.
- Prefer CHoCH after a clear **impulse / displacement** (not a quiet grind).
- Skip if price is **already far** from the CHoCH POI (chasing).
- Prefer London / NY sessions for gold volatility.
- Incomplete structure or no POI → **HOLD**.

## Folder layout

```
C:\trader\skills\
  gold-15m-choch-entry\
    SKILL.md
    gold_15m_choch_entry.py
    last_gold_15m_choch_scan.json
```

## How to run

```bash
python C:\trader\skills\gold-15m-choch-entry\gold_15m_choch_entry.py
python C:\trader\skills\gold-15m-choch-entry\gold_15m_choch_entry.py --bars 400
python C:\trader\skills\gold-15m-choch-entry\gold_15m_choch_entry.py --csv path\to\m15.csv
python C:\trader\skills\gold-15m-choch-entry\gold_15m_choch_entry.py --no-htf-filter
```

## Integration note

Standalone under `C:\trader\skills\gold-15m-choch-entry\`. Does **not** modify live AURUM `config.py` / `main.py`.
