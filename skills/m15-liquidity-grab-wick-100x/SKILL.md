---
name: m15-liquidity-grab-wick-100x
description: "TradingLab-style M15 liquidity grab: wick-only stop hunt, body closes back, reverse entry. From 'I Tested This Strategy 100 Times'."
source_video: "https://www.youtube.com/shorts/ud3rlnV17BA"
---

# M15 Liquidity Grab · Wick-Only Reversal (100× Tested)

Source short: **I Tested This Strategy 100 Times**  
URL: https://www.youtube.com/shorts/ud3rlnV17BA  
Creator: **TradingLab** — claimed strong sample performance (~78% on their 100-trade test in related captions). Educational only; past sample ≠ future results.

## What the video teaches (3 easy steps)

| Step | Rule |
|------|------|
| **1. Timeframe** | Use the **15-minute** chart |
| **2. Liquidity grab** | Find a **liquidity grab** at a clear high/low that closes with **only a wick** — the **body must not close beyond** the level (no body breakout) |
| **3. Reverse trade** | After the stop-hunt wick, trade the **reversal** (buy after low grab, sell after high grab), SL beyond the wick extreme |

This is simplified **ICT / liquidity** price action (comments often call it TJR/ICT-style simplified).

## Why “wick only” matters

| Candle at level | Meaning | Action |
|-----------------|---------|--------|
| **Wick** beyond swing / equal H/L, **body closes back** | Liquidity grab / stop hunt | **Setup valid** — prepare reverse |
| **Body closes** beyond the level | Real breakout / BOS | **Not** this strategy — skip or use break model |

## Long setup (grab below)

1. Mark sell-side liquidity: swing low, equal lows, session low.  
2. M15 candle **wicks below** the level then **closes back above** it (body above level).  
3. Prefer long lower wick (rejection).  
4. **BUY** on close of grab candle or next confirmation close higher.  
5. **SL** below wick extreme.  
6. **TP1** 1:2 R:R; **TP2** next buy-side liquidity / swing high.

## Short setup (grab above)

1. Mark buy-side liquidity: swing high, equal highs, session high.  
2. M15 candle **wicks above** the level then **closes back below** it.  
3. Prefer long upper wick.  
4. **SELL** on close or next confirmation lower.  
5. **SL** above wick extreme.  
6. **TP** 1:2 then next SSL / swing low.

## Hard filters

- Body close beyond level → **invalid** for this model.  
- Tiny wick (noise) → skip; need meaningful penetration vs ATR.  
- Prefer London / NY for gold & FX.  
- No clear level → HOLD.

## Folder layout

```
C:\trader\skills\
  m15-liquidity-grab-wick-100x\
    SKILL.md
    m15_liquidity_grab_wick_100x.py
    last_m15_liq_grab_scan.json
```

## How to run

```bash
python C:\trader\skills\m15-liquidity-grab-wick-100x\m15_liquidity_grab_wick_100x.py
python C:\trader\skills\m15-liquidity-grab-wick-100x\m15_liquidity_grab_wick_100x.py --bars 400
python C:\trader\skills\m15-liquidity-grab-wick-100x\m15_liquidity_grab_wick_100x.py --csv path\to\m15.csv
```

## Integration note

Standalone under `C:\trader\skills\m15-liquidity-grab-wick-100x\`. Does **not** modify live AURUM `config.py` / `main.py`.
