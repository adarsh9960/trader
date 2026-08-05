# AURUM-AI Trading System

A complete, production-ready, fully autonomous gold (XAUUSD) trading system that runs 24/5 on a Windows PC with MetaTrader 5 installed.

## Prerequisites
- **Windows PC**: MT5 only runs on Windows natively.
- **Python 3.11+**: Ensure Python is installed and added to PATH.
- **MetaTrader 5**: Installed and logged into your broker account.
- **Symbol**: XAUUSD (or GOLD) must be available in your broker's Market Watch.

## Step-by-step Setup
1. **Clone/Download** this project repository.
2. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```
3. Copy `.env.template` to `.env` and fill in your API keys.
4. Edit `config.py` with your MT5 login details (account, password, server, symbol).
5. Open MT5, log in, and ensure Auto Trading is enabled.
6. Run the system:
   ```bash
   python main.py
   ```
7. Open your browser and go to [http://localhost:5000](http://localhost:5000) for the dashboard.

## API Keys Needed (Free)
- **Anthropic API**: [console.anthropic.com](https://console.anthropic.com)
- **NewsAPI**: [newsapi.org](https://newsapi.org) (free tier = 100 req/day)
- **FinancialModelingPrep**: [financialmodelingprep.com](https://financialmodelingprep.com) (free tier)
- **Telegram Bot**: [@BotFather](https://t.me/botfather) on Telegram

## ⚠️ IMPORTANT WARNINGS
- **Test on DEMO account** for a minimum of 30 days before going live.
- **This is not financial advice.**
- **Never risk money you cannot afford to lose.**
- **Monitor the system** — do not run fully unattended on a live account.
- **Back up your `.env` file securely** — never share your API keys.

## How to run as Windows background service
You can use NSSM (Non-Sucking Service Manager) to run the bot as a background service:
1. Download NSSM and extract it.
2. Run `nssm install AurumTradingSystem` from the command prompt (as Admin).
3. Set the Path to your Python executable (`python.exe`).
4. Set the Arguments to `main.py`.
5. Set the Details -> Working directory to the project folder.
6. Click "Install service" and start it using `nssm start AurumTradingSystem`.

## Common errors and fixes
- **MT5 Initialization Failed**: Make sure MT5 is installed and closed, or open but the paths are correct. MT5 must be the 64-bit version.
- **Data Not Found**: Ensure `XAUUSD` is visible in the Market Watch in MT5.
- **ModuleNotFoundError**: Ensure all packages in `requirements.txt` are installed in your current environment.
