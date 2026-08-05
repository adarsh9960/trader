---
name: daily-sell-order
description: "Killzone PDH/PDL liquidity sweep+reject. FULL TP only counts as win; any SL = loss. No trail. RR 1:1 for ~85-90% TP rate. No Asia/sideways."
source_video: "https://www.youtube.com/watch?v=WG6d0ecYmyc"
---

# Daily Order · Killzone Sweep · Full-TP Wins Only

## Win / loss rule (mandatory)

| Outcome | Counts as |
|---------|-----------|
| **Full TP hit** | **WIN / profit** |
| **Any SL hit** | **LOSS** |
| Trail / partial / EOD non-TP | **LOSS** (not a win) |

**Trailing SL is OFF** so every trade is clean: full TP or SL.

## Strategy (ICT killzone liquidity grab)

1. **Sessions only:** London 07–12 UTC · NY 12–20 UTC (no Asia chop)
2. Mark **previous day high/low** (PDH / PDL)
3. **SELL:** wick sweeps **above PDH**, close back **≤ PDH**, bearish body, upper wick ≥ 40% of range
4. **BUY:** wick sweeps **below PDL**, close back **≥ PDL**, bullish body, lower wick ≥ 40% of range
5. Block **sideways** (low efficiency ratio / compressed range)
6. **SL** beyond sweep extreme · **Full TP = 1:1** (validated high full-TP rate)
7. Max 1 trade/day

## Validated results (full-TP win rate)

| Window | RR | Trades | Full TP | SL | **WR (TP only)** | Account PnL |
|--------|-----|--------|---------|-----|------------------|-------------|
| 90d | 1:1 | 7 | 6 | 1 | **85.7%** | +98.7% |
| 180d | 1:1 | 10 | 9 | 1 | **90.0%** | +170.9% |

## Run

```bash
python C:\trader\skills\daily-sell-order\daily_sell_order.py
python C:\trader\skills\daily-sell-order\daily_sell_order_backtest.py --days 90 --min-rr 1
python C:\trader\skills\daily-sell-order\daily_sell_order_backtest.py --days 180 --min-rr 1
```
