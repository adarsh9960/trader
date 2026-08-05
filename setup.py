import os
from utils.logger import log_info, log_success

def update_env_file(updates: dict):
    base_dir = os.path.dirname(os.path.abspath(__file__))
    env_path = os.path.join(base_dir, ".env")
    lines = []
    if os.path.exists(env_path):
        with open(env_path, "r") as f:
            lines = f.readlines()
            
    # Parse existing variables
    existing = {}
    for line in lines:
        if "=" in line and not line.strip().startswith("#"):
            k, v = line.split("=", 1)
            existing[k.strip()] = line
            
    # Apply updates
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
            
    # Append any new variables
    for k, v in updates.items():
        if k not in updated_keys:
            new_lines.append(f"{k}={v}\n")
            
    with open(env_path, "w") as f:
        f.writelines(new_lines)

def run_setup():
    print("═══════════════════════════════════════════════════════════════════")
    print("         AURUM-AI INITIAL CREDENTIAL SETUP")
    print("═══════════════════════════════════════════════════════════════════")
    
    account_choice = input("Which trading account do you want to configure (1 or 2)? [Default: 1]: ").strip()
    if account_choice not in ["1", "2"]:
        account_choice = "1"
        
    login = input("Enter MT5 Account ID: ").strip()
    password = input("Enter MT5 Password: ").strip()
    server = input("Enter MT5 Server (e.g., IC_Markets-Demo): ").strip()
    path = input("Enter MT5 Terminal Path (press Enter for default: C:/Program Files/MetaTrader 5/terminal64.exe): ").strip()
    if not path:
        path = r"C:\Program Files\MetaTrader 5\terminal64.exe"
        
    # Also set default ports
    port = "5000" if account_choice == "1" else "5001"
    
    updates = {
        f"MT5_LOGIN_{account_choice}": login,
        f"MT5_PASSWORD_{account_choice}": password,
        f"MT5_SERVER_{account_choice}": server,
        f"MT5_PATH_{account_choice}": path,
        f"DASHBOARD_PORT_{account_choice}": port
    }
    
    update_env_file(updates)
    log_success(f"Credentials and port settings for Account {account_choice} saved to .env successfully.")

if __name__ == "__main__":
    run_setup()
