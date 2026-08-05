---
name: gold-htf-ob-m1-execution
description: "XAUUSD H1/H4 Order Block + M1 execution (no M1 MSS/BOS). Wick start/mid + M1 FVG/OB confirmation, London/NY only, RR 1:3–1:4. Use when user runs /gold-htf-ob-m1, asks for HTF OB M1 entries, or SMC order-block gold execution."
---

# Gold · HTF Order Block + M1 Execution (XAUUSD)

High-precision multi-timeframe SMC system:

| Layer | TF | Role |
|-------|-----|------|
| Bias | **H4** | Trend filter for H1 OBs |
| POI | **H1 + H4** | Order Block identification only |
| Execution | **M1** | Liquidity sweep + displacement (no MSS/BOS) |

## Hard rules

1. **OB only on H1/H4** — never mark POI from M1 as primary zone  
2. **Trade with OB direction** — Bullish OB → BUY only · Bearish OB → SELL only  
3. **H4 bias** — H1 OB trades only in H4 trend direction  
4. **M1 has NO MSS/BOS requirement** — entry uses sweep + displacement + wick/FVG levels  
5. **Sessions** — London + New York only (avoid Asia)  
6. **Max 2 trades per session** · risk 0.5%–1%

## Order Block definition

| Type | Definition |
|------|------------|
| **Bullish OB** | Last **bearish** candle before strong **bullish** displacement that causes BOS |
| **Bearish OB** | Last **bullish** candle before strong **bearish** displacement that causes BOS |

Must show clear displacement + structure break on the HTF that produced the OB.

## M1 entry (no MSS / no BOS)

When price reaches the HTF OB zone:

1. **Liquidity sweep** — equal highs (BSL) or equal lows (SSL) taken on M1  
2. **Displacement candle** — strong body confirms OB direction  
3. **No MSS/BOS wait** — do not require M1 structure shift  

### Position split (100%)

| Leg | Size | Level |
|-----|------|--------|
| **A Wick Start** | 33% | Start of OB rejection wick (HTF projected) |
| **B Wick Mid** | 33% | 50% of OB wick |
| **C M1 confirm** | 34% | Pullback to M1 OB **or** M1 FVG after sweep+displacement |

## Stop loss

Fixed from **HTF OB wick extreme**:

- BUY → `OB wick low − 30 pips`  
- SELL → `OB wick high + 30 pips`  

XAUUSD pip = **0.10** price → 30 pips = **3.00**

## Take profit

| Target | RR | Action |
|--------|-----|--------|
| TP1 | 1:2 | Close **50%** |
| TP2 | 1:3 or 1:4 | Scale / runner |
| Final | — | Next HTF liquidity (EQH/EQL, PDH/PDL, swing) |

Minimum planned RR **1:3**.

## Filters (strict)

**Trade only:** London session · New York session  

**Avoid:** Asian low-vol · no-displacement OB · no liquidity sweep · choppy/sideways (flat ADX)

## Confluence (prefer)

- OB overlaps HTF/LTF **FVG**  
- Liquidity (EQH/EQL) swept before fill  
- Fresh (unmitigated) OB  

## Output per trade

- HTF OB type (Bullish/Bearish) + TF (H1/H4)  
- M1 confirmation (sweep + displacement — not MSS/BOS)  
- Entry levels (wick start, mid, M1 confirm)  
- SL · TP1/TP2/final · RR  
- Reasoning (HTF + LTF confluence)

## Run

```bash
python C:\trader\skills\gold-htf-ob-m1-execution\gold_htf_ob_m1_execution.py
python C:\trader\skills\gold-htf-ob-m1-execution\gold_htf_ob_m1_execution.py --bars-h1 400 --bars-m1 1500
```

## API

```python
from gold_htf_ob_m1_execution import run_setup

setup = run_setup(df_h1, df_h4, df_m1, trades_taken_session=0)
# setup.to_dict() → full trade plan or HOLD
```

Standalone — does **not** modify live AURUM `config.py` / `main.py`.
