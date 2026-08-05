import subprocess
import time
import os
import sys
import json
import re

def get_running_accounts():
    """Queries WMI to find all running main.py processes and their accounts."""
    running = []
    try:
        cmd = 'powershell -Command "Get-CimInstance Win32_Process -Filter \\"Name like \'python%\' and CommandLine like \'%main.py%\'\\" | Select-Object ProcessId, CommandLine | ConvertTo-Json"'
        result = subprocess.run(cmd, shell=True, capture_output=True, text=True)
        if not result.stdout.strip():
            return running
            
        try:
            data = json.loads(result.stdout)
            if not isinstance(data, list):
                data = [data]
        except Exception:
            return running

        my_pid = os.getpid()
        for item in data:
            pid = item.get("ProcessId")
            cmdline = item.get("CommandLine", "")
            if not pid or pid == my_pid:
                continue
                
            # Parse account ID from command line
            proc_account = "1"
            match = re.search(r'--account\s+(\S+)', cmdline)
            if match:
                proc_account = match.group(1)
            running.append({"pid": pid, "account": proc_account})
    except Exception:
        pass
    return running

def kill_account_process(pid, account):
    try:
        cmd = f"taskkill /F /PID {pid}"
        subprocess.run(cmd, shell=True, capture_output=True)
        print(f"Killed main.py process for account {account} (PID: {pid}).")
    except Exception as e:
        print(f"Error killing process {pid}: {e}")

def start_main(account):
    script_path = r"C:\trader\main.py"
    log_dir = r"C:\trader\logs"
    os.makedirs(log_dir, exist_ok=True)
    
    # Use separate stdout/stderr files per account
    stdout_file = os.path.join(log_dir, f"stdout_acc{account}.log")
    stderr_file = os.path.join(log_dir, f"stderr_acc{account}.log")
    for f in [stdout_file, stderr_file]:
        if os.path.exists(f):
            try: os.remove(f)
            except: pass
            
    cmd = f'powershell -Command "Start-Process python -ArgumentList \\"{script_path} --account {account}\\" -WorkingDirectory \\"{os.path.dirname(script_path)}\\" -NoNewWindow -RedirectStandardOutput \\"{stdout_file}\\" -RedirectStandardError \\"{stderr_file}\\""'
    subprocess.run(cmd, shell=True)
    print(f"Started main.py for account {account}.")

def main():
    # Parse command line argument --account
    target_account = None
    for i, arg in enumerate(sys.argv):
        if arg == "--account" and i + 1 < len(sys.argv):
            target_account = sys.argv[i + 1]
            break

    running_bots = get_running_accounts()

    if target_account:
        # Re-boot specific account
        print(f"Rebooting target account: {target_account}")
        target_bot = next((b for b in running_bots if str(b["account"]) == str(target_account)), None)
        if target_bot:
            kill_account_process(target_bot["pid"], target_bot["account"])
            time.sleep(2)
        start_main(target_account)
    else:
        # Reboot all running accounts, or start account 1 if none are running
        if running_bots:
            print(f"Rebooting {len(running_bots)} active trading account(s)...")
            accounts_to_restart = [b["account"] for b in running_bots]
            for bot in running_bots:
                kill_account_process(bot["pid"], bot["account"])
            time.sleep(2)
            for acc in accounts_to_restart:
                start_main(acc)
        else:
            print("No running bots detected. Starting Account 1 by default.")
            start_main("1")

if __name__ == "__main__":
    main()
