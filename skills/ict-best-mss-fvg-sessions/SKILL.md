---
name: ict-best-mss-fvg-sessions
description: "Best ICT model from short: liquidity sweep → market structure shift → FVG entry. ONLY Sydney, London, NY sessions. XAUUSD M5/H1. A+ conf≥78."
source_video: "https://www.youtube.com/shorts/sfS7oFoo9qA"
---

# ICT Best Strategy · Sweep → MSS → FVG (Sessions Only)

**Source short**: [Best ICT strategy out there](https://www.youtube.com/shorts/sfS7oFoo9qA)  
Tags: `#icttrading` `#marketstructure` `#forex`  

Classic high-accuracy ICT stack:

```
LIQUIDITY SWEEP  →  MARKET STRUCTURE SHIFT  →  FVG ENTRY
```

## Hard session filter (required)

Trade **only** these sessions (UTC). Everything else → **HOLD**.

| Session | UTC window | Notes |
|---------|------------|--------|
| **Sydney** | 21:00–06:00 | Sydney open / early Asia-Pac liquidity |
| **London** | 07:00–16:00 | London killzone + expansion |
| **New York** | 12:00–21:00 | NY open + London/NY overlap |
| **LONDON_NY_OVERLAP** | 12:00–16:00 | Best quality (bonus conf) |

**Not allowed**: pure dead zones outside these windows (e.g. late NY after 21:00 UTC until Sydney, or mid-gaps if any).

## Pipeline (all must pass)

1. **Session** — Sydney / London / NY only  
2. **H1 bias** — clear BULLISH or BEARISH structure  
3. **Liquidity** — mark BSL / SSL (swings, equals, session extremes)  
4. **Sweep** — wick through pool + close back (stop hunt)  
5. **MSS / CHoCH** — body close structure shift **with** sweep direction  
6. **FVG** — enter in displacement fair value gap (OB only as backup)  
7. **Risk** — SL beyond sweep · TP opposite liquidity · RR ≥ 1:2 · conf ≥ 78 · max **1 trade/day**

## Long (SSL hunt)

1. In allowed session + H1 bullish  
2. SSL swept → close back above  
3. Bullish MSS (close above recent swing high)  
4. Buy in bullish FVG · SL below sweep extreme · TP toward BSL  

## Short (BSL hunt)

1. In allowed session + H1 bearish  
2. BSL swept → close back below  
3. Bearish MSS (close below recent swing low)  
4. Sell in bearish FVG · SL above sweep extreme · TP toward SSL  

## Run

```bash
python C:\trader\skills\ict-best-mss-fvg-sessions\ict_best_mss_fvg_sessions.py
python C:\trader\skills\ict-best-mss-fvg-sessions\ict_best_mss_fvg_sessions.py --bars 600
```

`run_setup(df_m5, df_h1=None, trades_taken_today=0)`

Standalone — does **not** modify live AURUM core.
