---
name: price-action-strategy
description: "XAUUSD pure price-action A+ skill from all-Trading-book materials + Frank Miller S&D. Rebound / breakout / pattern retest only. No setup = no trade. Fixed SL/TP, conf≥85."
sources:
  - skills/all-Trading-book-skills/466303111-Price-Action-Strategy-Full-Course.docx
  - skills/all-Trading-book-skills/price-action-trading-PDF.pdf
  - skills/all-Trading-book-skills/Price-Action-Trading-Guide.pdf
  - skills/all-Trading-book-skills/Al-Brooks-Trading-Price-Action-Trends-(KohanFx.com).pdf
  - https://anyflip.com/wohhl/wupl (Frank Miller · Supply & Demand Trading Zones)
---

# Price Action Strategy (A+)

Standalone gold skill synthesized from your **all-Trading-book-skills** library and the Frank Miller supply/demand document.

## Philosophy (from the books)

| Principle | Source |
|-----------|--------|
| Trade **setup only** — forget news/crowd | Full Course DOCX |
| Price = supply vs demand | Full Course + PA PDF |
| **No indicator dependency** — structure + candles | Full Course + Dr Wealth guide |
| **HTF** for zones/bias, **LTF** for entry | PA PDF multi-timeframe |
| Two camps: **rebound** vs **breakout** | PA PDF |
| S/D bases: **RBR / DBD / RBD / DBR** | Frank Miller |
| **First touch** preferred; tested zones weaken | Frank Miller / S&D rules |
| Candle confirmation **compulsory** | Full Course |
| Avoid chasing long expansion candles — wait **retest** | Full Course |
| Strict SL · RR ≥ 1:2 (prefer 1:2.5–1:3) | Full Course + PA PDF |
| Risk first — control emotion, trade like a robot | Full Course |

## Models this skill trades

### 1. Zone rebound (reactive)
- Price tags fresh **demand** (BUY) or **supply** (SELL)
- Contraction / rejection candle (hammer, pin, engulfing, dragonfly/gravestone at zone)
- SL beyond zone extreme · TP opposite zone or RR 1:2.5

### 2. Breakout + retest
- Body close breaks HTF zone / swing
- Pullback retests broken boundary (resistance→support or support→resistance)
- No chase of the breakout expansion bar

### 3. Pattern neckline retest
- Double top / double bottom neckline break + retest (course patterns)
- Measured-move style target when structure allows

### 4. Continuation base (RBR / DBD)
- Compact base after impulse · first return into base edge with rejection

## Hard filters (no setup → HOLD)

1. London/NY killzone only (07–20 UTC)  
2. Max **2** trades/day  
3. HTF swing bias must not fight the entry (except clear RBD/DBR at HTF zone)  
4. Zone must be **fresh** (≤1 prior test preferred; max 2)  
5. Clean departure from base (≥0.6 ATR expansion)  
6. LTF confirmation candle quality ≥ threshold  
7. Risk 0.35–1.5 ATR · RR ≥ 2.0 · conf ≥ 87  
8. **First-touch** preferred (Miller); weak multi-touch pure rebounds blocked  

## Trade management (profit-bank mode)

Problem fixed: old trail locked ~0.25R while SL took full 1R → $3–4 wins vs $15 losses.

| Rule | Detail |
|------|--------|
| **Staged profit lock** | At +0.7R lock 0.15R · at +1.0R lock **0.75R** · at +1.3R lock 1.05R · then trail peak with only 0.18–0.30R giveback |
| **Peak giveback exit** | After ≥1.2R MFE, if close gives back ≥0.55R → exit at close (bank near high) |
| **Major S/R exit** | Only after ≥0.9R profit (no tiny scratches into full risk) |
| **Hard TP** | Prefer RR **1:2** (more hits) — taken first when tagged |
| **Max risk** | Cap SL ≤ 1.0 ATR so losers can't dwarf banked winners |

`manage_pa_position(...)` · `trail_mode="SR_TRAIL"` · `major_sr_levels=[...]`
8. Never enter mid-range chop without zone/pattern  

## Daily P&amp;L note

**No strategy can guarantee $100–$2000/day.** That outcome depends on capital, leverage, lot size, and market conditions. This skill maximizes *edge quality* and *R-multiple discipline* (book rules). With proper risk % on a larger account, multiple full-TP days can approach aggressive dollar targets; on a micro account, expect small $ even when edge is right.

## How to run

```bash
python C:\trader\skills\price-action-strategy\price_action_strategy.py
python C:\trader\skills\price-action-strategy\price_action_strategy.py --bars 500
```

## Integration

- `run_setup(m5, h1=None, trades_taken_today=0)` for multi-skill / live scanners  
- Does **not** modify `config.py` / `main.py`  
- Fixed SL/TP (no trail in skill design)
