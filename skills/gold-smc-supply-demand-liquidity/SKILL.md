---
name: gold-smc-supply-demand-liquidity
description: "XAUUSD SMC + Supply/Demand + Liquidity. HARD: sweep+zone, conf≥75, max 2/day, no flat ADX/mixed structure."
source_video: "https://www.youtube.com/shorts/7HD5ZG2MmeQ"
---

# Gold · SMC + Supply & Demand + Liquidity (XAUUSD)

Source short: **Gold Trading Strategy Explained - SMC, Supply and demand, liquidity**  
URL: https://www.youtube.com/shorts/7HD5ZG2MmeQ

## HARD quality rails (loss reduction)

| Rule | Value |
|------|--------|
| **Require sweep** | Liquidity sweep (BSL/SSL) **mandatory** |
| **Require zone** | Price **at** matching demand (long) or supply (short) |
| **Min confidence** | **≥ 75** |
| **Max trades / day** | **2** |
| **No flat market** | ADX(14) **&lt; 20** → HOLD |
| **No mixed structure** | HTF bias must be **BULLISH** or **BEARISH** (not NEUTRAL unless sweep quality ≥ 0.7 + fresh zone) |

### Direction rules
- **BUY only** if: SSL/BSL sweep supports BUY **and** price in **demand** zone **and** bias allows  
- **SELL only** if: sweep supports SELL **and** price in **supply** zone  
- **No zone-only trades** (zone without sweep = HOLD)  
- Prefer **fresh** (unmitigated) zones  

### Optional boosts (for conf)
- Displacement after sweep  
- CHoCH/MSS  
- HTF bias aligned  

If conf &lt; 80 and no disp/CHoCH → still HOLD (marginal).

## Long / short (when rails pass)

1. Sweep into zone  
2. Enter at zone  
3. SL beyond sweep extreme / zone  
4. TP opposite liquidity · min R:R **1:2**  

## API

```python
run_setup(df, htf_df=None, trades_taken_today=0)
# trades_taken_today: pass from backtest/live so max 2/day is enforced correctly
```

## Folder

```
C:\trader\skills\gold-smc-supply-demand-liquidity\
  SKILL.md
  gold_smc_sd_liquidity_setup.py
  last_gold_smc_scan.json
```

## Run

```bash
python C:\trader\skills\gold-smc-supply-demand-liquidity\gold_smc_sd_liquidity_setup.py
```

## Integration

Standalone. Multi-skill backtest passes `trades_taken_today` and min conf 75 for this skill.
