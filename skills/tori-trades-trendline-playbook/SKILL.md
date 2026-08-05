---
name: tori-trades-trendline-playbook
description: "Tori Trades Playbook (Scribd 907054649): Action+Safety lines, bounce/break/retest, trail SL along safety, exit on safety body-close break. XAUUSD H1/H4."
playbook: "https://www.scribd.com/document/907054649/Tori-Trades-Playbook"
playlist: "https://www.youtube.com/playlist?list=PL3NrHhGiBRFpd-BjOWvyoc6Xr2GQ2yKdb"
channel: "Tori Trades"
---

# Tori Trades · Trendline Playbook

**Playbook**: [Tori Trades Playbook (Scribd)](https://www.scribd.com/document/907054649/Tori-Trades-Playbook)  
**Playlist**: [Learn To Trade](https://www.youtube.com/playlist?list=PL3NrHhGiBRFpd-BjOWvyoc6Xr2GQ2yKdb)  
**Instrument**: XAUUSD (H1 primary; H4 optional / preferred structure)

Pure price action — **no indicators**. Entries, risk, trailing, and exits are ruled by two lines.

## Action Line vs Safety Line

| Line | Role |
|------|------|
| **Action Line** | **When to enter** — bounce touch, or body close through the TL (break) |
| **Safety Line** | **Where risk lives** + **trail SL** + **exit when broken** |

### Bounce
- Action = Safety = **same trendline**
- Enter on touch + rejection
- **Trail SL along the line** as new swings form
- **Close on body close through the line** (invalidation)

### Break (2-touch or 3-touch)
- Broken TL → **Action Line**
- **Opposing TL** → **Safety Line**
- Enter on break (or break + retest for A+)
- Risk = distance entry → safety (skip if too wide)
- **Trail stop along safety line**
- **Close when price body-closes through safety**

## Valid trendline

1. ≥ **2** touches (break) / ≥ **3** (A+ bounce / 3-touch break)  
2. Touches **spaced** (≥ 6 bars) — not clustered  
3. **~1 week+** of structure preferred  
4. **Shallow slope** (not ultra-steep)  
5. Line **holds price** (not sliced through)  
6. Breaks need **body close**, not wick-only  

## Management (critical — now coded)

```
manage_tori_position(...)
  1. Project safety line price over time (slope × hours)
  2. Trail SL under/over safety with buffer (wicks won't gun you)
  3. EXIT if body close breaks safety → TRAIL_SAFETY or SL
  4. Honor hard TP if hit first
```

## Run

```bash
python C:\trader\skills\tori-trades-trendline-playbook\tori_trades_trendline_playbook.py
python C:\trader\skills\tori-trades-trendline-playbook\tori_trades_trendline_playbook.py --bars 500
```

`run_setup(df_h1, df_h4=None, trades_taken_today=0, a_plus_only=True)`

Returns setup with `safety_slope`, `safety_y0`, `safety_type`, `trail_mode="SAFETY_LINE"`.

Multi-skill backtest uses these fields to **trail + close on safety break** for `tori_trendline` only.
