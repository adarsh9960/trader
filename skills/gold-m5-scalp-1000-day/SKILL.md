---
name: gold-m5-scalp-1000-day
description: "XAUUSD M5 gold scalping: EMA+MACD+RSI. ONLY London/NY high-volume sessions. NEVER sideways markets."
source_video: "https://www.youtube.com/shorts/SAp50jYpzg8"
---

# Best Gold Scalping Strategy · M5 (SimplySafeFx style)

Source short: **Best Gold Scalping Strategy for $1000 a day**  
URL: https://www.youtube.com/shorts/SAp50jYpzg8  
Creator: **SimplySafeFx**

> **Disclaimer:** “$1000 a day” is marketing. Real P&amp;L depends on capital and risk.

## HARD RULES (non-negotiable)

### 1. High-volume sessions only — London & New York
| Session | UTC | Trade? |
|---------|-----|--------|
| **London** | 07:00–16:00 | ✅ Yes |
| **New York** | 12:00–21:00 | ✅ Yes |
| **London/NY overlap** | 12:00–16:00 | ✅ Best |
| **Asia / off hours** | all other times | ❌ **NEVER** |

Callers cannot disable this (`enforce_session` is forced **True**).

### 2. Never trade sideways markets
Block entry if **any**:
- **ADX(14) &lt; 20** → ranging / no trend
- **EMA9–EMA21 spread &lt; 0.15× ATR** → flat stack
- **ATR collapsed** vs recent average + messy EMAs
- **EMA 9/21/50 tangled** with weak ADX

Wait for **clear trend** (clean EMA stack + ADX ≥ 20).

## Strategy layers (when session + trend OK)

| Layer | Tool | Role |
|-------|------|------|
| Trend | EMA 9 / 21 / 50 | Direction |
| Momentum | MACD (12,26,9) | Histogram agree |
| Strength | RSI (14) | Avoid extremes |
| Trigger | EMA bounce or 9/21 cross | Entry |

## Long / short

- **BUY:** bull stack, MACD≥0, RSI 45–72, bounce/cross  
- **SELL:** bear stack, MACD≤0, RSI 28–55, bounce/cross  
- **SL:** 1.0× ATR · **TP:** 1.5–2.0× ATR  

## Folder

```
C:\trader\skills\gold-m5-scalp-1000-day\
  SKILL.md
  gold_m5_scalp_1000_day.py
  last_gold_m5_scalp_scan.json
```

## Run

```bash
python C:\trader\skills\gold-m5-scalp-1000-day\gold_m5_scalp_1000_day.py
python C:\trader\skills\gold-m5-scalp-1000-day\gold_m5_scalp_1000_day.py --bars 600
```

## Integration

Standalone. Does not modify live AURUM `config.py` / `main.py`.  
Backtest/live callers must **not** pass session bypass — skill ignores it.
