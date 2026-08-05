---
name: smc-liquidity-m1-entry
description: "Guardeer HTF A+: L5 Liquidity + L11 TRUE ICT (Fractal+Bias+Structure+Liquidity). H1+H4 levels, SB/OB entry, 1 trade/day, conf≥78."
source_video_l5: "https://www.youtube.com/watch?v=zCj2SWbpmOk"
source_video_l11: "https://www.youtube.com/watch?v=0zmD8iYhvpc"
---

# Guardeer HTF A+ · L5 Liquidity + L11 TRUE ICT

| Video | Title | URL |
|-------|--------|-----|
| **L5** | What Is LIQUIDITY? In SMC | https://www.youtube.com/watch?v=zCj2SWbpmOk |
| **L11** | FRACTAL + BIAS + STRUCTURE + LIQUIDITY = TRUE ICT | https://www.youtube.com/watch?v=0zmD8iYhvpc |

Channel: **Guardeer** · Adapted for **XAUUSD**.

## Formula (Lecture 11)

```
FRACTAL  +  BIAS  +  STRUCTURE  +  LIQUIDITY  =  TRUE ICT
```

All four pillars must pass. Missing any pillar → **HOLD**.

| Pillar | What we enforce |
|--------|------------------|
| **1. FRACTAL** | Nested H4 / H1 / LTF structure tell the **same story** (no opposing TF) |
| **2. BIAS** | Clear H4 bias + **dealing range**: buy **discount/OTE**, sell **premium/OTE** |
| **3. STRUCTURE** | HTF context + LTF **structure break (BOS/CHoCH/MSS)** OR **order block** retest |
| **4. LIQUIDITY** | H1+H4 BSL/SSL map · fresh H1 sweep · IRL→ERL draw on opposite liquidity |

## Pipeline (combined L5 + L11)

1. **H4** — structure bias (BULLISH / BEARISH only)  
2. **H1 dealing range** — premium / discount / OTE (0.618–0.786)  
3. **H1 + H4** — mark BSL / SSL (EQH/EQL, PDH/PDL, swings)  
4. **H1 sweep** — wick through pool + close back (stop hunt)  
5. **IRL/ERL** — classify sweep; target opposite external liquidity  
6. **Fractal check** — H4 + H1 + M5 do not fight the trade direction  
7. **LTF entry** — only after **structure break** OR **order block**  
8. **Risk** — 1 trade/day · RR ≥ 1:2 · conf ≥ 78  

## Long (SSL hunt) — A+

1. H4 BULLISH · price in **discount** or **OTE discount**  
2. Fractal: H1/LTF not bearish against H4  
3. SSL swept on H1 → close back above  
4. M5 bullish structure break **or** bullish OB retest  
5. BUY · SL beyond sweep · TP toward BSL / ERL draw · 1/day  

## Short (BSL hunt) — A+

1. H4 BEARISH · price in **premium** or **OTE premium**  
2. Fractal: H1/LTF not bullish against H4  
3. BSL swept on H1 → close back below  
4. M5 bearish structure break **or** bearish OB retest  
5. SELL · SL beyond sweep · TP toward SSL / ERL draw · 1/day  

## Hard rules

| Rule | Value |
|------|--------|
| Levels TF | H1 + H4 |
| Entry | Structure break **or** order block only |
| Fractal | Required (L11) |
| Premium/Discount | Required (L11) |
| Max trades/day | **1** |
| Min conf | **78** |
| Min RR | **1:2** (prefer 1:3) |

## Run

```bash
python C:\trader\skills\smc-liquidity-m1-entry\smc_liquidity_m1_entry.py
python C:\trader\skills\smc-liquidity-m1-entry\smc_liquidity_m1_30d_backtest.py --balance 50 --days 30
```

`run_setup(df_h1, df_h4, df_ltf, trades_taken_today=0)`

Standalone — does **not** modify live AURUM `config.py` / `main.py`.
