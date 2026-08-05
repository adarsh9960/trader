import sys
import os
import subprocess
import json
import time

# Parse command line argument --account before importing other modules
active_account = "1"
for i, arg in enumerate(sys.argv):
    if arg == "--account" and i + 1 < len(sys.argv):
        active_account = sys.argv[i + 1]
        break
os.environ["ACTIVE_ACCOUNT"] = active_account

# Add current directory to path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dotenv import load_dotenv
load_dotenv()

import MetaTrader5 as mt5
import config
from core.mt5_connector import MT5Connector
from utils.telegram_alerts import TelegramAlerter
from core.trade_executor import TradeExecutor

def get_running_pid(account_id):
    """Returns the PID of the running main.py process for a specific account, or None."""
    try:
        # Query WMI for python process running main.py specifically (excluding powershell/cmd query processes)
        cmd = 'powershell -Command "Get-CimInstance Win32_Process -Filter \\"Name like \'python%\' and CommandLine like \'%main.py%\'\\" | Select-Object ProcessId, CommandLine | ConvertTo-Json"'
        result = subprocess.run(cmd, shell=True, capture_output=True, text=True)
        if not result.stdout.strip():
            return None
            
        try:
            data = json.loads(result.stdout)
            if not isinstance(data, list):
                data = [data]
        except Exception:
            return None

        my_pid = os.getpid()
        for item in data:
            pid = item.get("ProcessId")
            cmdline = item.get("CommandLine", "")
            if not pid or pid == my_pid:
                continue
                
            # Parse account ID from command line
            proc_account = "1"
            import re
            match = re.search(r'--account\s+(\S+)', cmdline)
            if match:
                proc_account = match.group(1)
                
            if str(proc_account) == str(account_id):
                return int(pid)
    except Exception as e:
        pass
    return None

def start_bot():
    pid = get_running_pid(active_account)
    if pid:
        return f"Trading system for account {active_account} is ALREADY running (PID: {pid})."

    try:
        # Start main.py in the background
        script_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "main.py")
        cmd = f'powershell -Command "Start-Process python -ArgumentList \\"{script_path} --account {active_account}\\" -WorkingDirectory \\"{os.path.dirname(script_path)}\\" -NoNewWindow"'
        subprocess.run(cmd, shell=True, check=True)
        
        # Wait a moment and verify
        time.sleep(2)
        new_pid = get_running_pid(active_account)
        if new_pid:
            return f"Successfully started trading system for account {active_account} in background (PID: {new_pid})."
        else:
            return f"Attempted to start trading system for account {active_account}, but process could not be verified. Check logs/main.py."
    except Exception as e:
        return f"Failed to start trading system for account {active_account}: {e}"

def stop_bot():
    pid = get_running_pid(active_account)
    if not pid:
        return f"Trading system for account {active_account} is NOT running."

    try:
        # Forcefully terminate the process
        cmd = f"taskkill /F /PID {pid}"
        subprocess.run(cmd, shell=True, check=True)
        return f"Successfully stopped trading system process for account {active_account} (PID: {pid})."
    except Exception as e:
        return f"Failed to stop trading system process: {e}"

def get_status():
    pid = get_running_pid(active_account)
    status_str = "RUNNING" if pid else "STOPPED"
    
    # Check MT5 connection and account info
    mt5_conn = MT5Connector()
    mt5_status = "Disconnected"
    acct_details = {}
    positions_count = 0
    open_positions = []
    
    if mt5_conn.connect():
        mt5_status = "Connected"
        acc = mt5_conn.get_account_info()
        if acc:
            acct_details = {
                "balance": acc.get("balance", 0.0),
                "equity": acc.get("equity", 0.0),
                "profit": acc.get("profit", 0.0),
                "free_margin": acc.get("free_margin", 0.0)
            }
        
        # Get open positions for symbols
        for sym in mt5_conn.discovered_symbols:
            pos = mt5_conn.get_open_positions(sym, only_bot_trades=False)
            if pos:
                positions_count += len(pos)
                open_positions.extend(pos)
        
        mt5_conn.disconnect()
    
    result = {
        "bot_status": status_str,
        "bot_pid": pid,
        "mt5_status": mt5_status,
        "account": acct_details,
        "open_positions_count": positions_count,
        "open_positions": open_positions
    }
    return json.dumps(result, indent=2)

def close_all():
    mt5_conn = MT5Connector()
    if not mt5_conn.connect():
        return "Error: Could not connect to MT5 to close positions."
    
    alerter = TelegramAlerter()
    executor = TradeExecutor(mt5_conn, alerter)
    
    closed_count = 0
    for sym in mt5_conn.discovered_symbols:
        pos = mt5_conn.get_open_positions(sym, only_bot_trades=False)
        if pos:
            closed_count += len(pos)
            executor.close_all_positions(sym, reason="Telegram CLI Force Close")
            
    mt5_conn.disconnect()
    return f"Successfully processed close commands for all open symbols. Closed {closed_count} positions."

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python cli.py [start|stop|status|close-all]")
        sys.exit(1)
        
    cmd = sys.argv[1].lower()
    if cmd == "start":
        print(start_bot())
    elif cmd == "stop" or cmd == "exit":
        print(stop_bot())
    elif cmd == "status":
        print(get_status())
    elif cmd == "close-all":
        print(close_all())
    else:
        print(f"Unknown command: {cmd}")
        print("Usage: python cli.py [start|stop|status|close-all]")
        sys.exit(1)
