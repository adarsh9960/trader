---
name: liquidity-sweep-7mms
description: "Liquidity Sweep 7-MMS Smart Money Trap setup (SMC). Use for XAUUSD/gold trade decisions from the Liquidity Sweep + Smart Money Trap guide."
source_video: "https://www.youtube.com/shorts/c4pwJ33eCMw"
---

# Liquidity Sweep · 7 MMS · Smart Money Trap (SMC)

Source short: **Liquidity Sweep 7 MMS Strategy | Smart Money Trap का पूरा राज़ | SMC Strategy**  
URL: https://www.youtube.com/shorts/c4pwJ33eCMw

This skill teaches the AI how **smart money traps retail** with a liquidity sweep, then reverses. Do **not** chase breakouts; wait for the trap to complete.

## Core idea (from the setup)

| Retail sees | Smart money does |
|-------------|------------------|
| Break of high/low = “trend continue” | Sweep stop-loss liquidity (BSL/SSL), then reverse |
| Enter on breakout | Enter after sweep + structure flip + POI retest |
| SL just beyond level (easy meat) | SL **beyond the sweep extreme** |

**Liquidity is fuel.** Institutions need resting stops above equal highs / below equal lows, PDH/PDL, and swing highs/lows. They **sweep** those pools, fill orders, then drive price the other way — that is the **Smart Money Trap**.

## 7-step MMS pipeline (execute in order)

1. **HTF bias** — Daily / H4 structure: bullish (HH/HL) or bearish (LH/LL). Prefer trades **with** bias; counter-trend only after clear CHoCH.
2. **Mark external liquidity** — PDH/PDL, swing high/low, equal highs (buy-side liquidity / BSL), equal lows (sell-side / SSL).
3. **Liquidity sweep (trap)** — Price **wicks beyond** the pool (takes stops) but does **not** hold; closes back inside range. Wick beyond level = sweep; body close beyond = true BOS (different model).
4. **Displacement** — Strong impulsive candle(s) away from the swept level (smart money commitment).
5. **CHoCH / MSS** — First structural flip after the sweep (close-based break of opposing swing). Confirms trap direction.
6. **POI entry** — Order Block and/or Fair Value Gap left by displacement. Enter on return/tap (limit or market on confirmation).
7. **Risk & targets** — SL beyond sweep extreme (+ small buffer). TP1 opposite internal liquidity / equal levels; TP2 external opposite liquidity (next PDH/PDL or swing). Min R:R **1:2** (prefer 1:3).

## Long setup (buy after SSL sweep)

1. Bias bullish **or** CHoCH up after bearish leg.
2. Price sweeps **sell-side liquidity** (PDL / equal lows / swing low) — wick below, close back above.
3. Displacement up + bullish CHoCH/MSS.
4. Enter long at bullish OB / FVG.
5. SL below sweep low. TP toward BSL (equal highs / PDH / swing high).

## Short setup (sell after BSL sweep)

1. Bias bearish **or** CHoCH down after bullish leg.
2. Price sweeps **buy-side liquidity** (PDH / equal highs / swing high) — wick above, close back below.
3. Displacement down + bearish CHoCH/MSS.
4. Enter short at bearish OB / FVG.
5. SL above sweep high. TP toward SSL (equal lows / PDL / swing low).

## Hard filters (AI must respect)

- No entry **at** the breakout — only **after** sweep + CHoCH + POI.
- Body close rules for BOS/CHoCH (wicks alone ≠ structure break).
- Prefer London / NY kill zones for gold (XAUUSD).
- Skip high-impact news window if news risk is HIGH.
- If steps 3–6 incomplete → **HOLD / NO_VALID_SETUP**.

## Folder layout

```
C:\trader\skills\
  liquidity-sweep-7mms\
    SKILL.md
    liquidity_sweep_7mms_setup.py
    last_7mms_scan.json   # auto-written on each run
```

## How to run the Python guide

```bash
# Scan latest MT5 XAUUSD (if terminal open)
python C:\trader\skills\liquidity-sweep-7mms\liquidity_sweep_7mms_setup.py

# Or analyze a CSV with columns: time,open,high,low,close
python C:\trader\skills\liquidity-sweep-7mms\liquidity_sweep_7mms_setup.py --csv path\to\ohlc.csv

# Last N bars
python C:\trader\skills\liquidity-sweep-7mms\liquidity_sweep_7mms_setup.py --bars 500
```

Output JSON fields: `decision` (BUY|SELL|HOLD), `setup_steps`, `entry`, `stop_loss`, `take_profit_1`, `take_profit_2`, `rr`, `reasoning`.

## Integration note

This skill is **standalone** under `C:\trader\skills\liquidity-sweep-7mms\`. It does not modify `config.py`, `main.py`, or live risk settings. Wire it into the bot only when the user explicitly asks.
