import MetaTrader5 as mt5
import sys

if not mt5.initialize():
    print("MT5 Init Failed")
    sys.exit()

symbol = "XAUUSD." # Checking universal match from logs
# Let's try discovery first to be sure
symbols = mt5.symbols_get()
for s in symbols:
    if "XAUUSD" in s.name.upper() or "GOLD" in s.name.upper():
        symbol = s.name
        break

tick = mt5.symbol_info_tick(symbol)
if tick:
    print(f"Symbol: {symbol}")
    print(f"Bid: {tick.bid}")
    print(f"Ask: {tick.ask}")

# Check H4 range
rates = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_H4, 0, 50)
if rates is not None:
    import pandas as pd
    df = pd.DataFrame(rates)
    print(f"H4 High (50): {df['high'].max()}")
    print(f"H4 Low (50): {df['low'].min()}")
    print(f"Equilibrium (0.5): {(df['high'].max() + df['low'].min()) / 2}")

mt5.shutdown()
