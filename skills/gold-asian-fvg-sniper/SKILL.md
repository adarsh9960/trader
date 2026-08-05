---
name: gold-asian-fvg-sniper
description: "XAUUSD Asian-session SMC strategy: liquidity sweep + FVG sniper entry during Asia."
source_video: "https://www.youtube.com/shorts/q0oAAQLATNg"
---

# Killer Gold Asian Session · FVG Sniper Entry (SMC)

Source short: **Killer strategy for gold Asian session**  
URL: https://www.youtube.com/shorts/q0oAAQLATNg  
Hashtags from video: `#xauusd #fvg #sniperentry #daytrading #smc`  
Creator: **Trader in making**

## What the video is about

Trade **gold (XAUUSD)** in the **Asian session** with **Smart Money Concepts**:

1. Respect the **Asian range / liquidity** (stops build at session highs & lows).  
2. Wait for a **liquidity sweep** (stop hunt) of that range or nearby swing.  
3. **Displacement** leaves a **Fair Value Gap (FVG)**.  
4. **Sniper entry** = limit/market when price **retraces into the FVG** (often 50% of the gap).  
5. Tight **SL** beyond the sweep extreme; target **1:2–1:3** (Asia often doesn’t run forever).

## Asian session window (UTC)

| Window | UTC | Notes |
|--------|-----|--------|
| Core Asia | **00:00–07:00** | Main box for range & FVGs |
| Extended | 22:00–07:00 | Sydney → Tokyo (optional) |

Script default: **00:00–07:00 UTC**.

## Long sniper (BUY)

1. During/after Asia liquidity: price **sweeps SSL** (Asian low / swing low) with wick.  
2. Strong **bullish displacement** creates **bullish FVG**.  
3. Price **pulls back into FVG** (sniper zone; prefer 50% fill).  
4. Enter **BUY**.  
5. **SL** below sweep low.  
6. **TP1** 1:2 R:R; **TP2** Asian high / next BSL (cap aggression in Asia).

## Short sniper (SELL)

1. Sweep **BSL** (Asian high / swing high).  
2. Bearish displacement → **bearish FVG**.  
3. Retest FVG from below.  
4. Enter **SELL**.  
5. **SL** above sweep high.  
6. **TP** 1:2 then Asian low / SSL.

## Hard filters

- Prefer setups **inside Asian hours** (or FVG formed in Asia, retest still “fresh”).  
- Body-close **through** level without rejection = breakout, not sniper FVG model.  
- FVG already fully filled / mitigated → skip.  
- No chase: if price is far past FVG without retest → **HOLD**.  
- Asia R:R often **1:2** (not 1:5 London runners).

## Folder layout

```
C:\trader\skills\
  gold-asian-fvg-sniper\
    SKILL.md
    gold_asian_fvg_sniper.py
    last_gold_asian_fvg_scan.json
```

## How to run

```bash
python C:\trader\skills\gold-asian-fvg-sniper\gold_asian_fvg_sniper.py
python C:\trader\skills\gold-asian-fvg-sniper\gold_asian_fvg_sniper.py --bars 500
python C:\trader\skills\gold-asian-fvg-sniper\gold_asian_fvg_sniper.py --csv path\to\m5.csv
python C:\trader\skills\gold-asian-fvg-sniper\gold_asian_fvg_sniper.py --allow-outside-asia
```

## Integration note

Standalone. Does **not** modify live AURUM `config.py` / `main.py`.
