from flask import Flask, render_template, jsonify, request
import json
import os
import sys

# Add parent directory to path so we can import config
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config

app = Flask(__name__)

def get_data(filename, default):
    path = os.path.join(config.DATA_DIR, filename)
    if os.path.exists(path):
        try:
            with open(path, "r") as f:
                return json.load(f)
        except:
            return default
    return default

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/api/data")
def api_data():
    cache = get_data("market_cache.json", {})
    trades = get_data("trade_log.json", [])
    
    # Process trades for display
    active_trades = [t for t in trades if t.get("status") == "OPEN"]
    closed_trades = [t for t in trades if t.get("status") != "OPEN"][-20:]
    
    return jsonify({
        "cache": cache,
        "active_trades": active_trades,
        "history": closed_trades,
        "config": {
            "mt5_login": config.MT5_LOGIN,
            "mt5_server": config.MT5_SERVER
        }
    })

@app.route("/api/config", methods=["POST"])
def update_config():
    data = request.json
    login = data.get("login")
    password = data.get("password")
    server = data.get("server")
    path = data.get("path", "")
    
    if not all([login, password, server]):
        return jsonify({"success": False, "error": "Missing fields"}), 400
        
    # Helper to update env file
    env_path = os.path.join(config.BASE_DIR, ".env")
    lines = []
    if os.path.exists(env_path):
        with open(env_path, "r") as f:
            lines = f.readlines()
            
    active_account = getattr(config, "ACTIVE_ACCOUNT", "1")
    updates = {
        f"MT5_LOGIN_{active_account}": login,
        f"MT5_PASSWORD_{active_account}": password,
        f"MT5_SERVER_{active_account}": server,
        f"MT5_PATH_{active_account}": path
    }
    
    new_lines = []
    updated_keys = set()
    for line in lines:
        if "=" in line and not line.strip().startswith("#"):
            k, v = line.split("=", 1)
            k = k.strip()
            if k in updates:
                new_lines.append(f"{k}={updates[k]}\n")
                updated_keys.add(k)
            else:
                new_lines.append(line)
        else:
            new_lines.append(line)
            
    for k, v in updates.items():
        if k not in updated_keys:
            new_lines.append(f"{k}={v}\n")
            
    with open(env_path, "w") as f:
        f.writelines(new_lines)
        
    # Reload config
    config.MT5_LOGIN = int(login)
    config.MT5_PASSWORD = password
    config.MT5_SERVER = server
    config.MT5_PATH = path
    
    return jsonify({"success": True})

@app.route("/api/backtest")
def run_backtest():
    try:
        import subprocess
        # Execute the Guardeer swing backtest script
        result = subprocess.run(
            [sys.executable, "backtest_guardeer.py"],
            capture_output=True,
            text=True,
            cwd=config.BASE_DIR,
            timeout=30
        )
        
        # Load the generated JSON reports
        path_15 = os.path.join(config.DATA_DIR, "guardeer_backtest_15days.json")
        path_30 = os.path.join(config.DATA_DIR, "guardeer_backtest_30days.json")
        
        report_15 = {}
        report_30 = {}
        
        if os.path.exists(path_15):
            with open(path_15, "r") as f:
                report_15 = json.load(f)
        if os.path.exists(path_30):
            with open(path_30, "r") as f:
                report_30 = json.load(f)
                
        return jsonify({
            "success": True,
            "report_15": report_15,
            "report_30": report_30,
            "output": result.stdout
        })
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


if __name__ == "__main__":
    if config.DASHBOARD_ENABLED:
        app.run(host="0.0.0.0", port=config.DASHBOARD_PORT, debug=False)
