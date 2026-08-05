# Production strategy stack (current)

## Decision

After multi-skill 90–180d tests:

| Skill | Result |
|-------|--------|
| **smc_liq_m1** | **Only consistent winner** (~+$57 / 90d standalone, +$142 in elite multi) |
| All others | Drawdown when stacked |

## Live + multi-skill = SMC ONLY

```
smc-liquidity-m1-entry  →  PRODUCTION (only skill that trades)
```

Everything else is **offline** for live orders and multi-skill backtest.

### Optional offline research skills (not live)

- `daily-sell-order` — killzone sweep (good standalone full-TP stats, but diluted SMC when mixed)
- tori, asian FVG, H1 TL, 15m CHoCH, SMC SD, ICT sessions, m5 scalp, 7mms, m15 grab

## Entry modes (restored — skill-native)

| Skill | Entry |
|-------|--------|
| **All skills** (smc, asian FVG, tori, H1 TL, …) | **MARKET** + each skill's own SL / TP |
| Limit@SL rewrite | **OFF** — caused small trail wins vs full SL losses and 90%+ unfilled pendings |

Trail-runner / trail-TP is **OFF** in multi-skill backtest (full hard TP).

## smc_liq_m1 rules (enforced)

1. Guardeer L5 + L11: Fractal + Bias + Structure + Liquidity  
2. H4 bias · H1 sweep · M5 structure break or order block  
3. **Killzone only** 07–20 UTC (no Asia)  
4. **Full TP 1:2** (no stretch runners)  
5. **No trailing** in multi/live full-TP mode  
6. Max **1 trade/day**  
7. Conf ≥ **82**  
8. **Market entry only** (no limit@SL rewrite)

## Commands

```bash
# Live (SMC only)
python C:\trader\skills\execute_live_skill_order.py

# Scan only
python C:\trader\skills\smc-liquidity-m1-entry\smc_liquidity_m1_entry.py

# Backtest
python C:\trader\skills\smc-liquidity-m1-entry\smc_liquidity_m1_30d_backtest.py --days 90 --balance 50
python C:\trader\skills\multi_skill_30d_backtest.py --days 90 --balance 50
```

## 90d SMC standalone (latest)

- Capital $50 → ~$107 (**+$57 / +115%**)  
- Trades 5 · WR 60% (with its trail accounting) · PF 2.18  
- Killzone + 1:2 TP cap applied going forward  

Do **not** re-enable other skills until each alone shows positive 90d equity with full-TP win definition.
