---
name: gold-h1-trendline-break-retest
description: "XAUUSD H1 A+ 3-touch TL break+retest. Tori Action/Safety: trail SL along safety line; close on body-close TL/safety break. conf≥86, killzone+EMA."
---

# Gold H1 · A+ Trendline Break + Retest (Tori management)

Source short: **$1,000 Trading Gold Futures**  
URL: https://www.youtube.com/shorts/npyrt3DsuvQ  
Management model: **Tori Trades Action Line + Safety Line** (same as playbook skill)

## Entry (unchanged quality rails)

1. ≥ **3 spaced touches**, multi-day span  
2. Body-close **break** with displacement  
3. Fresh **retest** rejection (no chase)  
4. Killzone 07–20 UTC · EMA21/50 bias  
5. conf ≥ **86** · RR ≥ 1:2 (prefer 1:2.5)

## Management (Tori-style — now active)

| Concept | Role |
|---------|------|
| **Action Line** | Broken TL — entry on retest |
| **Safety Line** | Opposing TL if available, else flipped action TL |
| **Trail SL** | Move SL along safety as structure advances |
| **Exit** | Body close **through** safety / TL → close trade (`SAFETY_BREAK` / `TRAIL_SAFETY`) |

```python
manage_h1_tl_position(...)   # also aliased as manage_tori_position
```

Setup returns: `safety_slope`, `safety_y0`, `safety_type`, `trail_mode="SAFETY_LINE"`.

Multi-skill treats `gold_h1_trendline` like `tori_trendline` for trail + TL-break exit.

## Run

```bash
python C:\trader\skills\gold-h1-trendline-break-retest\gold_h1_trendline_break_retest.py
```
