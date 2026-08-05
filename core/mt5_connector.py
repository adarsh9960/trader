import MetaTrader5 as mt5
import pandas as pd
import time
import os
import subprocess
import threading
from datetime import datetime, timezone
import config
from utils.logger import log_info, log_error, log_success, log_warning

# Win32 show commands
_SW_HIDE = 0
_SW_MINIMIZE = 6
_SW_SHOWMINNOACTIVE = 7
_SW_RESTORE = 9


class MT5Connector:
    def __init__(self):
        self.login = config.MT5_LOGIN
        self.password = config.MT5_PASSWORD
        self.server = config.MT5_SERVER
        self.symbol = config.MT5_SYMBOL
        self.oil_symbol = "WTI"
        self.dxy_symbol = None
        self.magic_number = 20240101
        self._headless = bool(getattr(config, "MT5_HEADLESS", True))
        self._hide_thread = None
        self._hide_stop = threading.Event()

    def _mt5_path(self) -> str:
        mt5_path = config.MT5_PATH or ""
        if mt5_path:
            mt5_path = str(mt5_path).replace("/", "\\")
        return mt5_path

    def _is_terminal_process_running(self) -> bool:
        """True if any terminal64.exe is running."""
        try:
            r = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq terminal64.exe", "/NH"],
                capture_output=True,
                text=True,
                timeout=10,
            )
            out = (r.stdout or "").lower()
            return "terminal64.exe" in out
        except Exception:
            return False

    def _launch_terminal_headless(self) -> bool:
        """
        Start terminal64.exe in the background without stealing focus.
        MT5 has no true headless mode — we launch minimized/hidden, then hide GUI.
        """
        path = self._mt5_path()
        if not path or not os.path.isfile(path):
            log_warning(f"MT5 path not found for headless launch: {path}")
            return False
        if self._is_terminal_process_running():
            log_info("MT5 terminal already running — will attach and hide.")
            return True
        try:
            log_info(f"Launching MT5 headless in background: {path}")
            # Prefer ShellExecute SW_HIDE so the window never steals focus
            try:
                import ctypes
                rc = ctypes.windll.shell32.ShellExecuteW(
                    None, "open", path, None, os.path.dirname(path), _SW_HIDE
                )
                # ShellExecute returns >32 on success
                if int(rc) <= 32:
                    raise OSError(f"ShellExecute failed code={rc}")
            except Exception as e:
                log_warning(f"ShellExecute hide launch failed ({e}); using minimized Popen.")
                si = subprocess.STARTUPINFO()
                si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                si.wShowWindow = _SW_SHOWMINNOACTIVE
                subprocess.Popen(
                    [path],
                    cwd=os.path.dirname(path) or None,
                    startupinfo=si,
                    close_fds=True,
                )
            # Give terminal time to boot before initialize()
            for i in range(15):
                if self._is_terminal_process_running():
                    time.sleep(2)
                    return True
                time.sleep(1)
            log_warning("MT5 process not detected after launch wait.")
            return False
        except Exception as e:
            log_error(f"Failed to launch MT5 headless: {e}")
            return False

    def _enum_mt5_hwnds(self):
        """Collect all top-level MT5 / MetaQuotes window handles."""
        try:
            import win32gui
        except ImportError:
            return []

        hwnds = []
        classes = (
            "MetaQuotes::MetaTrader::5.00",
            "MetaQuotes::MetaTrader::4.00",
        )

        def _cb(hwnd, _):
            try:
                if not win32gui.IsWindowVisible(hwnd) and not win32gui.IsIconic(hwnd):
                    # still collect hidden ones so we can keep them hidden
                    pass
                cls = win32gui.GetClassName(hwnd) or ""
                title = win32gui.GetWindowText(hwnd) or ""
                if cls in classes or "MetaTrader" in title or "MetaQuotes" in cls:
                    hwnds.append(hwnd)
            except Exception:
                pass
            return True

        try:
            win32gui.EnumWindows(_cb, None)
        except Exception:
            # Fallback single-window find
            for cls in classes:
                h = win32gui.FindWindow(cls, None)
                if h:
                    hwnds.append(h)
        return list(dict.fromkeys(hwnds))

    def _hide_terminal_windows(self, retries: int = 8, delay: float = 0.5) -> int:
        """Hide all MT5 GUI windows (headless). Returns number of windows hidden."""
        try:
            import win32gui
            import win32con
        except ImportError:
            log_warning("pywin32 not available — cannot hide MT5 window.")
            return 0

        hidden = 0
        for _ in range(max(1, retries)):
            hwnds = self._enum_mt5_hwnds()
            for hwnd in hwnds:
                try:
                    # Hide completely from desktop + taskbar focus
                    win32gui.ShowWindow(hwnd, win32con.SW_HIDE)
                    # Extra: minimize no-activate if hide is undone by MT5
                    try:
                        win32gui.ShowWindow(hwnd, win32con.SW_SHOWMINNOACTIVE)
                        win32gui.ShowWindow(hwnd, win32con.SW_HIDE)
                    except Exception:
                        pass
                    hidden += 1
                except Exception:
                    pass
            if hidden:
                break
            time.sleep(delay)
        return hidden

    def _start_headless_keeper(self):
        """Background loop: re-hide MT5 if it flashes a window (dialogs, updates)."""
        if self._hide_thread and self._hide_thread.is_alive():
            return
        self._hide_stop.clear()

        def _loop():
            while not self._hide_stop.is_set():
                try:
                    self._hide_terminal_windows(retries=1, delay=0.1)
                except Exception:
                    pass
                self._hide_stop.wait(20)

        self._hide_thread = threading.Thread(
            target=_loop, daemon=True, name="MT5HeadlessKeeper"
        )
        self._hide_thread.start()

    def stop_headless_keeper(self):
        self._hide_stop.set()

    def _force_enable_algo_trading(self):
        """Attempts to programmatically enable Algo Trading using GUI automation."""
        if self._headless:
            # Showing/focusing the window would break headless — skip GUI toggle
            term = mt5.terminal_info()
            if term and term.trade_allowed:
                return True
            log_warning(
                "Algo Trading is OFF. Enable it once in MT5: "
                "Tools → Options → Expert Advisors → Allow algorithmic trading "
                "(then restart; headless mode will not open the GUI)."
            )
            return False
        try:
            from pywinauto.application import Application
            import win32gui
            
            # Find the MT5 window handle
            hwnd = win32gui.FindWindow("MetaQuotes::MetaTrader::5.00", None)
            if not hwnd:
                log_warning("Could not find MT5 window to force-enable Algo Trading.")
                return False
                
            log_info("Attempting to force-enable Algo Trading via GUI automation...")
            app = Application().connect(handle=hwnd)
            main_window = app.window(handle=hwnd)
            
            # Bring to front briefly to ensure shortcut works
            main_window.set_focus()
            
            # MT5 Shortcut for Algo Trading is Ctrl+E
            main_window.type_keys("^e") 
            time.sleep(1) # Wait for terminal to process
            
            # Verify if it worked
            term = mt5.terminal_info()
            if term and term.trade_allowed:
                log_success("Successfully enabled Algo Trading via GUI automation.")
                return True
            else:
                log_warning("GUI automation toggle attempted but Algo Trading is still disabled.")
                return False
        except Exception as e:
            log_error(f"Failed to force-enable Algo Trading: {e}")
            return False

    def _cleanup_terminal(self):
        """Kills any hanging MT5 terminal processes to ensure a clean start."""
        try:
            log_info("Attempting to kill hanging MT5 processes...")
            # Use taskkill to forcefully end any terminal64.exe instances
            subprocess.run(["taskkill", "/F", "/IM", "terminal64.exe", "/T"], 
                           capture_output=True, check=False)
            time.sleep(3) # Wait for OS to release resources
        except Exception as e:
            log_error(f"Error during terminal cleanup: {e}")

    def connect(self, login=None, password=None, server=None) -> bool:
        """Connects to an MT5 account. Proactively attempts login if credentials exist."""
        use_login = login if login is not None else self.login
        use_password = password if password is not None else self.password
        use_server = server if server is not None else self.server
        self._headless = bool(getattr(config, "MT5_HEADLESS", True))
        
        log_info(
            f"Connecting to MT5 (Account: {use_login}, Server: {use_server}"
            f"{', headless' if self._headless else ''})..."
        )

        mt5_path = self._mt5_path()

        # 0. Headless: start terminal in background first (no focus steal)
        if self._headless:
            self._launch_terminal_headless()
        
        # 1. Initialize Terminal
        # Always normalize path to backslashes - forward slashes from dashboard/setup cause
        # "The filename, directory name, or volume label syntax is incorrect." (ERROR_INVALID_NAME)
        init_ok = mt5.initialize(path=mt5_path) if mt5_path else mt5.initialize()
        if not init_ok:
            # Retry once after forced headless launch / short wait
            log_warning(f"MT5 init failed ({mt5.last_error()}); retrying after launch wait…")
            if self._headless:
                self._launch_terminal_headless()
            time.sleep(3)
            init_ok = mt5.initialize(path=mt5_path) if mt5_path else mt5.initialize()
        if not init_ok:
            log_error(f"MT5 Terminal Init failed. Error: {mt5.last_error()}")
            return False

        # Headless → hide GUI; otherwise small window for manual watch
        if self._headless:
            n = self._hide_terminal_windows(retries=10, delay=0.4)
            if n:
                log_success(f"MT5 running headless in background ({n} window(s) hidden).")
            else:
                log_warning("MT5 initialized but no window found to hide (may already be hidden).")
            self._start_headless_keeper()
        else:
            self._resize_terminal_window(480, 300)

        # 2. Attempt Login if credentials provided
        if use_login and use_password and use_server:
            log_info(f"Attempting automated login for account {use_login}...")
            if mt5.login(int(use_login), password=use_password, server=use_server):
                log_success(f"Successfully logged in to account {use_login}")
            else:
                log_warning(f"Automated login failed for {use_login}. Error: {mt5.last_error()}")
                log_info("Attempting to attach to existing manual session instead...")

        # Re-hide after login (MT5 often flashes UI on account attach)
        if self._headless:
            time.sleep(0.5)
            self._hide_terminal_windows(retries=3, delay=0.3)

        # 3. Verify Session (either from login above or existing manual session)
        acc = mt5.account_info()
        if acc is not None and acc.login > 0:
            log_success(f"Session Active: Account: {acc.login} | Server: {acc.server} | Balance: {acc.balance}")
            self.login = acc.login
            self.server = acc.server
            
            # Update config if it was None (auto-discovery from manual session)
            if not config.MT5_LOGIN: config.MT5_LOGIN = acc.login
            if not config.MT5_SERVER: config.MT5_SERVER = acc.server

            # Algo trading check (no GUI toggle when headless)
            term = mt5.terminal_info()
            if term and not term.trade_allowed:
                self._force_enable_algo_trading()
            
            # 4. Symbol Discovery
            self.discovered_symbols = self.discover_symbols()
            if self._headless:
                self._hide_terminal_windows(retries=2, delay=0.2)
            return True
        else:
            log_error("No active session found. Please log in manually in MT5 or provide credentials in config.py.")
            return False

    def _resize_terminal_window(self, width=480, height=300):
        """Resizes the MT5 terminal window to a specific size using Windows API."""
        try:
            import win32gui
            import win32con
            
            log_info(f"Setting terminal window size to {width}x{height}...")
            # Wait a few seconds for GUI to initialize if it was just opened
            for _ in range(5):
                hwnd = win32gui.FindWindow("MetaQuotes::MetaTrader::5.00", None)
                if hwnd:
                    # Bring to normal state if minimized/maximized
                    win32gui.ShowWindow(hwnd, win32con.SW_NORMAL)
                    # Move to coordinates (100, 100) and resize
                    win32gui.MoveWindow(hwnd, 100, 100, width, height, True)
                    log_success(f"Terminal window resized to {width}x{height} successful.")
                    return True
                time.sleep(1)
            log_warning("Could not find MT5 window to resize.")
            return False
        except Exception as e:
            log_error(f"Error resizing terminal window: {e}")
            return False

    def discover_symbols(self) -> list:
        """Dynamically finds available symbol names for requested segments (GOLD, DXY, OIL)."""
        all_mt5_symbols = mt5.symbols_get()
        if not all_mt5_symbols:
            log_warning("No symbols found in MT5 terminal. Using default from config.")
            return [config.MT5_SYMBOL]

        terminal_names = [s.name for s in all_mt5_symbols]
        verified = {"GOLD": None, "DXY": None, "OIL": None}

        # Priority patterns for each segment
        patterns = {
            "GOLD": ["XAUUSD", "GOLD", "XAU"],
            "DXY": ["USDX", "DXY", "DX", "USDIndex", "DOLLAR_INDX"],
            "OIL": ["USOIL", "WTI", "XTIUSD", "CRUDOIL", "CL-OIL", "UKOIL"]
        }
        
        # Symbols to EXPLICITLY ignore for certain categories
        exclusions = {
            "DXY": ["NDX", "NAS100", "US100", "DE30", "GER30", "UK100", "FRA40"]
        }

        log_info("Performing universal symbol discovery...")
        
        for segment, seeds in patterns.items():
            found_symbol = None
            
            # 1. First try: Exact match for common names (with any suffix)
            for seed in seeds:
                for name in terminal_names:
                    # Check if this name is in exclusion list for this segment
                    is_excluded = False
                    for ex in exclusions.get(segment, []):
                        if ex.upper() in name.upper():
                            is_excluded = True
                            break
                    if is_excluded: continue

                    base_name = name.split('.')[0] if '.' in name else name
                    if base_name.upper() == seed.upper():
                        info = mt5.symbol_info(name)
                        if info and info.trade_mode != mt5.SYMBOL_TRADE_MODE_DISABLED:
                            found_symbol = name
                            break
                if found_symbol: break
                
            # 2. Second try: Fuzzy containment if not found (with exclusions)
            if not found_symbol:
                for seed in seeds:
                    # Skip very short seeds for fuzzy matching to avoid false positives (like 'DX' matching 'NDX')
                    if len(seed) < 3 and seed != "DX": continue 
                    
                    for name in terminal_names:
                        # Exclusions check
                        is_excluded = False
                        for ex in exclusions.get(segment, []):
                            if ex.upper() in name.upper():
                                is_excluded = True
                                break
                        if is_excluded: continue

                        if seed.upper() in name.upper():
                            info = mt5.symbol_info(name)
                            if info and info.trade_mode != mt5.SYMBOL_TRADE_MODE_DISABLED:
                                found_symbol = name
                                break
                    if found_symbol: break
            
            if found_symbol:
                if mt5.symbol_select(found_symbol, True):
                    log_success(f"Universal Match: {segment} -> {found_symbol}")
                    verified[segment] = found_symbol
                else:
                    log_warning(f"Found {found_symbol} for {segment} but could not select it.")
            
        # Update system state based on discovery
        if verified["GOLD"]:
            self.symbol = verified["GOLD"]
            config.MT5_SYMBOL = self.symbol
        else:
            log_warning("Could not discover GOLD symbol. Falling back to config.")
            self.symbol = config.MT5_SYMBOL

        self.dxy_symbol = verified["DXY"]
        self.oil_symbol = verified["OIL"] if verified["OIL"] else "WTI"

        log_info(f"System Auto-Configured -> Gold: {self.symbol}, DXY: {self.dxy_symbol}, Oil: {self.oil_symbol}")
        
        # Only return Gold for the primary trading loop
        self.discovered_symbols = [self.symbol]
        return self.discovered_symbols
    def disconnect(self):
        mt5.shutdown()
        log_info("MT5 Disconnected.")

    def get_account_info(self) -> dict:
        if not mt5.terminal_info():
            self.connect()
        acc = mt5.account_info()
        if not acc:
            raise Exception("Failed to get account info from MT5")
        return {
            "balance": acc.balance,
            "equity": acc.equity,
            "margin": acc.margin,
            "free_margin": acc.margin_free,
            "profit": acc.profit,
            "currency": acc.currency
        }

    def get_ohlcv(self, symbol, timeframe, count) -> pd.DataFrame:
        """Fetches OHLCV data with better error handling and retries."""
        for attempt in range(3):
            try:
                # Ensure symbol is selected (sometimes it drops from market watch)
                mt5.symbol_select(symbol, True)
                
                rates = mt5.copy_rates_from_pos(symbol, timeframe, 0, count)
                if rates is not None and len(rates) > 0:
                    df = pd.DataFrame(rates)
                    df['time'] = pd.to_datetime(df['time'], unit='s')
                    return df[['time', 'open', 'high', 'low', 'close', 'tick_volume']].rename(columns={'tick_volume': 'volume'})
                
                err = mt5.last_error()
                log_warning(f"Attempt {attempt+1}/3: Failed to fetch data for {symbol}. MT5 Error: {err}")
                
                # If history is missing, MT5 might need a moment to download it
                if err[0] == mt5.RES_S_OK: # Sometimes returns Success but 0 results if syncing
                    log_info(f"Syncing history for {symbol}... waiting 2s")
                    time.sleep(2)
                else:
                    time.sleep(1)
            except Exception as e:
                log_error(f"Error fetching OHLCV: {e}")
                time.sleep(1)
                
        raise Exception(f"Failed to fetch {count} candles for {symbol} at timeframe {timeframe}. Check if symbol is valid and history is available.")

    def get_current_price(self, symbol) -> dict:
        tick = mt5.symbol_info_tick(symbol)
        if not tick:
            raise Exception(f"Could not get tick data for {symbol}")
        
        info = mt5.symbol_info(symbol)
        if not info:
            raise Exception(f"Could not get symbol info for {symbol}")

        point = info.point
        # Standardize pip calculation (for gold typically point size * 10 or similar depending on broker, let's assume raw point difference)
        spread_pips = (tick.ask - tick.bid) / point
        
        return {
            "bid": tick.bid,
            "ask": tick.ask,
            "spread": spread_pips,
            "time": tick.time
        }

    def get_all_timeframe_data(self, symbol) -> dict:
        data = {}
        data["weekly"] = self.get_ohlcv(symbol, config.MT5_TIMEFRAMES["weekly"], config.WEEKLY_CANDLES)
        data["daily"] = self.get_ohlcv(symbol, config.MT5_TIMEFRAMES["daily"], config.DAILY_CANDLES)
        data["h4"] = self.get_ohlcv(symbol, config.MT5_TIMEFRAMES["h4"], config.H4_CANDLES)
        data["h1"] = self.get_ohlcv(symbol, config.MT5_TIMEFRAMES["h1"], config.H1_CANDLES)
        data["m30"] = self.get_ohlcv(symbol, config.MT5_TIMEFRAMES["m30"], config.M30_CANDLES)
        data["m15"] = self.get_ohlcv(symbol, config.MT5_TIMEFRAMES["m15"], config.M15_CANDLES)
        data["m10"] = self.get_ohlcv(symbol, config.MT5_TIMEFRAMES["m10"], config.M10_CANDLES)
        data["m5"] = self.get_ohlcv(symbol, config.MT5_TIMEFRAMES["m5"], config.M5_CANDLES)
        data["m1"] = self.get_ohlcv(symbol, config.MT5_TIMEFRAMES["m1"], config.M1_CANDLES)
        return data

    def get_symbol_info(self, symbol):
        return mt5.symbol_info(symbol)

    def _send_order(self, request) -> dict:
        for _ in range(2):
            result = mt5.order_send(request)
            if result and result.retcode == mt5.TRADE_RETCODE_DONE:
                return {
                    "success": True, 
                    "ticket": result.order, 
                    "entry_price": result.price, 
                    "error": None
                }
            time.sleep(1)
            
        err = result.comment if result else "Unknown MT5 Error"
        return {"success": False, "ticket": None, "entry_price": None, "error": err}

    def _get_filling_mode(self, symbol) -> int:
        """Determines the best filling mode for the symbol/broker."""
        info = mt5.symbol_info(symbol)
        if not info: return mt5.ORDER_FILLING_IOC
        
        filling = info.filling_mode
        # Use numeric values if constants are missing in some library versions
        # SYMBOL_FILLING_FOK = 1, SYMBOL_FILLING_IOC = 2
        if filling & 1: # SYMBOL_FILLING_FOK
            return mt5.ORDER_FILLING_FOK
        elif filling & 2: # SYMBOL_FILLING_IOC
            return mt5.ORDER_FILLING_IOC
        else:
            return mt5.ORDER_FILLING_RETURN

    def _validate_trade_levels(self, symbol, direction, price, sl, tp) -> tuple:
        """Ensures SL/TP levels are valid and respect Stops Level."""
        info = mt5.symbol_info(symbol)
        if not info: return False, "Symbol not found"
        
        point = info.point
        stops_level = info.trade_stops_level * point
        digits = info.digits
        
        # 1. Basics: Sell SL must be above price, Buy SL must be below
        # We skip validation if SL or TP is 0 (meaning not set)
        if direction == "BUY":
            if sl > 0 and sl >= price: return False, f"BUY SL {sl} must be < entry {price}"
            if tp > 0 and tp <= price: return False, f"BUY TP {tp} must be > entry {price}"
            
            if sl > 0 and abs(price - sl) < stops_level:
                sl = round(price - (stops_level + 2*point), digits)
            if tp > 0 and abs(price - tp) < stops_level:
                tp = round(price + (stops_level + 2*point), digits)
        else: # SELL
            if sl > 0 and sl <= price: return False, f"SELL SL {sl} must be > entry {price}"
            if tp > 0 and tp >= price: return False, f"SELL TP {tp} must be < entry {price}"
            
            if sl > 0 and abs(price - sl) < stops_level:
                sl = round(price + (stops_level + 2*point), digits)
            if tp > 0 and abs(price - tp) < stops_level:
                tp = round(price - (stops_level + 2*point), digits)
                
        return True, (sl, tp)

    def place_market_order(self, symbol, direction, lots, sl, tp, comment="") -> dict:
        tick = mt5.symbol_info_tick(symbol)
        if not tick: return {"success": False, "error": "Could not get tick"}
        
        price = tick.ask if direction == "BUY" else tick.bid
        
        # Validate levels
        valid, result = self._validate_trade_levels(symbol, direction, price, sl, tp)
        if not valid:
            return {"success": False, "error": result}
        sl, tp = result
        
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": float(lots),
            "type": mt5.ORDER_TYPE_BUY if direction == "BUY" else mt5.ORDER_TYPE_SELL,
            "price": price,
            "sl": float(sl),
            "tp": float(tp),
            "deviation": 50, # Increased deviation for high volatility
            "magic": self.magic_number,
            "comment": comment,
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": self._get_filling_mode(symbol),
        }
        return self._send_order(request)

    def place_pending_order(self, symbol, direction, order_type, lots, entry, sl, tp, comment="") -> dict:
        info = mt5.symbol_info(symbol)
        if not info: return {"success": False, "error": "Symbol not found"}
        
        tick = mt5.symbol_info_tick(symbol)
        digits = info.digits
        
        entry = round(float(entry), digits)
        
        # Validate levels
        valid, result = self._validate_trade_levels(symbol, direction, entry, sl, tp)
        if not valid:
            return {"success": False, "error": result}
        sl, tp = result

        if order_type == "STOP":
            if direction == "BUY" and entry <= tick.ask:
                 return {"success": False, "error": f"Invalid BUY STOP: {entry} <= {tick.ask}"}
            if direction == "SELL" and entry >= tick.bid:
                 return {"success": False, "error": f"Invalid SELL STOP: {entry} >= {tick.bid}"}

        action_type = mt5.ORDER_TYPE_BUY_LIMIT if order_type == "LIMIT" else mt5.ORDER_TYPE_BUY_STOP
        if direction == "SELL":
            action_type = mt5.ORDER_TYPE_SELL_LIMIT if order_type == "LIMIT" else mt5.ORDER_TYPE_SELL_STOP
            
        request = {
            "action": mt5.TRADE_ACTION_PENDING,
            "symbol": symbol,
            "volume": float(lots),
            "type": action_type,
            "price": entry,
            "sl": float(sl),
            "tp": float(tp),
            "magic": self.magic_number,
            "comment": comment,
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": self._get_filling_mode(symbol),
        }
        return self._send_order(request)

    def place_limit_order(self, symbol, direction, lots, entry, sl, tp, comment="") -> dict:
        return self.place_pending_order(symbol, direction, "LIMIT", lots, entry, sl, tp, comment)

    def modify_sl_tp(self, ticket, new_sl=None, new_tp=None) -> bool:
        position = mt5.positions_get(ticket=ticket)
        if not position:
            return False
        pos = position[0]
        
        sl = float(new_sl) if new_sl is not None else pos.sl
        tp = float(new_tp) if new_tp is not None else pos.tp
        
        # Simple validation
        if sl == pos.sl and tp == pos.tp:
            return True # No change needed

        # Validate levels against Stops Level
        direction = "BUY" if pos.type == mt5.ORDER_TYPE_BUY else "SELL"
        tick = mt5.symbol_info_tick(pos.symbol)
        if not tick: return False
        
        price = tick.bid if direction == "BUY" else tick.ask # Close price for current position
        valid, result = self._validate_trade_levels(pos.symbol, direction, pos.price_current, sl, tp)
        if not valid:
            log_warning(f"Aborting SL/TP modification: {result}")
            return False
        sl, tp = result
            
        request = {
            "action": mt5.TRADE_ACTION_SLTP,
            "symbol": pos.symbol,
            "position": ticket,
            "sl": sl,
            "tp": tp
        }
        res = mt5.order_send(request)
        if res and res.retcode == mt5.TRADE_RETCODE_DONE:
            return True
        else:
            log_error(f"Failed to modify SL/TP for ticket {ticket}. Code: {res.retcode if res else 'No Result'}")
            return False

    def modify_sl(self, ticket, new_sl) -> bool:
        return self.modify_sl_tp(ticket, new_sl=new_sl)

    def close_partial(self, ticket, lots_to_close) -> bool:
        position = mt5.positions_get(ticket=ticket)
        if not position:
            return False
        pos = position[0]
        action = mt5.ORDER_TYPE_SELL if pos.type == mt5.ORDER_TYPE_BUY else mt5.ORDER_TYPE_BUY
        price = mt5.symbol_info_tick(pos.symbol).bid if pos.type == mt5.ORDER_TYPE_BUY else mt5.symbol_info_tick(pos.symbol).ask
        
        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": pos.symbol,
            "volume": float(lots_to_close),
            "type": action,
            "position": ticket,
            "price": price,
            "deviation": 20,
            "magic": self.magic_number,
            "comment": "Partial Close",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": mt5.ORDER_FILLING_IOC,
        }
        res = mt5.order_send(request)
        return res and res.retcode == mt5.TRADE_RETCODE_DONE

    def close_position(self, ticket) -> bool:
        position = mt5.positions_get(ticket=ticket)
        if not position:
            return False
        return self.close_partial(ticket, position[0].volume)

    def get_open_positions(self, symbol, only_bot_trades=True) -> list:
        positions = mt5.positions_get(symbol=symbol)
        if not positions:
            return []
        
        res = []
        for p in positions:
            if only_bot_trades and p.magic != self.magic_number:
                continue
                
            direction = "BUY" if p.type == mt5.ORDER_TYPE_BUY else "SELL"
            pips = 0 # Approximate
            if direction == "BUY":
                pips = (p.price_current - p.price_open) / mt5.symbol_info(symbol).point
            else:
                pips = (p.price_open - p.price_current) / mt5.symbol_info(symbol).point
                
            res.append({
                "ticket": p.ticket,
                "symbol": p.symbol,
                "direction": direction,
                "lots": p.volume,
                "entry": p.price_open,
                "sl": p.sl,
                "tp": p.tp,
                "profit": p.profit,
                "pips": pips,
                "time": p.time,
                "magic": p.magic
            })
        return res

    def get_todays_trades(self) -> list:
        # Get start of today (local time of the terminal/account is better, but UTC is safer)
        now = datetime.now()
        start_of_day = datetime(now.year, now.month, now.day)
        
        deals = mt5.history_deals_get(start_of_day, now)
        if not deals:
            return []
            
        res = []
        for d in deals:
            # We filter by magic number to only track THIS bot's trades
            if d.magic == self.magic_number:
                # ENTRY_OUT means a trade was closed
                if d.entry == mt5.DEAL_ENTRY_OUT:
                    res.append({
                        "ticket": d.order,
                        "symbol": d.symbol,
                        "type": "SELL" if d.type == mt5.DEAL_TYPE_BUY else "BUY", # DEAL_TYPE_BUY on exit means it was a SELL trade
                        "direction": "CLOSE",
                        "profit": d.profit + d.commission + d.swap,
                        "time": datetime.fromtimestamp(d.time).strftime('%H:%M:%S')
                    })
                elif d.entry == mt5.DEAL_ENTRY_IN:
                    res.append({
                        "ticket": d.order,
                        "symbol": d.symbol,
                        "type": "BUY" if d.type == mt5.DEAL_TYPE_BUY else "SELL",
                        "direction": "OPEN",
                        "profit": 0,
                        "time": datetime.fromtimestamp(d.time).strftime('%H:%M:%S')
                    })
        return res

    def get_daily_profit(self) -> float:
        trades = self.get_todays_trades()
        return sum(t['profit'] for t in trades if t['direction'] == "CLOSE")

    def get_initial_balance(self) -> float:
        """Attempts to find the initial deposit (funded amount) from history."""
        try:
            # Look back 1 year to find the first deposit
            from_date = datetime.now() - pd.Timedelta(days=365)
            to_date = datetime.now()
            
            history = mt5.history_deals_get(from_date, to_date)
            if history:
                # Filter for balance operations (deposits)
                deposits = [d for d in history if d.type == mt5.DEAL_TYPE_BALANCE and d.profit > 0]
                if deposits:
                    # Return the sum of deposits or the first one
                    return float(deposits[0].profit)
            
            # Fallback to current balance if no deposit found
            acc = mt5.account_info()
            return float(acc.balance) if acc else 0.0
        except Exception as e:
            log_error(f"Error fetching initial balance: {e}")
            return 0.0
