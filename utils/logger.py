import logging
import colorama
from colorama import Fore, Style
import os
from datetime import datetime
from collections import deque

# Initialize colorama
colorama.init(autoreset=True)

# ── Rolling log buffer (last 50 lines, used for terminal refresh) ──
LOG_BUFFER = deque(maxlen=50)

def get_log_buffer():
    """Returns a snapshot of the last N log lines (with ANSI colour codes)."""
    return list(LOG_BUFFER)

class ColoredFormatter(logging.Formatter):
    COLORS = {
        'INFO': Fore.WHITE,
        'SUCCESS': Fore.GREEN,
        'TRADE': Fore.GREEN,
        'WARNING': Fore.YELLOW,
        'ERROR': Fore.RED,
        'GROQ': Fore.CYAN,
        'PRICE': Fore.BLUE
    }

    def format(self, record):
        level_name = record.levelname
        # We can pass a custom 'type' in 'extra' to change the tag
        log_type = getattr(record, 'log_type', level_name)
        if log_type == 'CLAUDE': log_type = 'GROQ'
        color = self.COLORS.get(log_type, Fore.WHITE)
        
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        message = record.getMessage()
        
        line = f"{Style.DIM}[{timestamp}]{Style.RESET_ALL} {color}[{log_type}]{Style.RESET_ALL} {message}"
        LOG_BUFFER.append(line)   # ← store for terminal refresh
        return line

import config

def setup_logger():
    # Ensure logs directory exists
    if not os.path.exists(config.LOGS_DIR):
        os.makedirs(config.LOGS_DIR)

    date_str = datetime.now().strftime("%Y-%m-%d")
    active_acc = getattr(config, "ACTIVE_ACCOUNT", "1")
    log_file = os.path.join(config.LOGS_DIR, f"aurum_acc{active_acc}_{date_str}.log")

    logger = logging.getLogger("AURUM")
    logger.setLevel(logging.DEBUG)

    # Console handler
    ch = logging.StreamHandler()
    ch.setLevel(logging.INFO)
    ch.setFormatter(ColoredFormatter())

    # File handler
    fh = logging.FileHandler(log_file)
    fh.setLevel(logging.DEBUG)
    file_formatter = logging.Formatter("[%(asctime)s] [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    fh.setFormatter(file_formatter)

    logger.addHandler(ch)
    logger.addHandler(fh)

    return logger

logger = setup_logger()

# Helper functions for custom log types
def log_info(msg): logger.info(msg)
def log_success(msg): logger.info(msg, extra={"log_type": "SUCCESS"})
def log_trade(msg): logger.info(msg, extra={"log_type": "TRADE"})
def log_warning(msg): logger.warning(msg, extra={"log_type": "WARNING"})
def log_error(msg): logger.error(msg, extra={"log_type": "ERROR"})
def log_claude(msg): logger.info(msg, extra={"log_type": "CLAUDE"})
def log_price(msg): logger.info(msg, extra={"log_type": "PRICE"})

def log_claude_decision(decision):
    if decision.get("decision") != "HOLD":
        conf = decision.get("confidence", {}).get("score", 0)
        reason = decision.get("reasoning_summary", "")
        log_claude(f"{decision['decision']} signal detected | Confidence: {conf}% | {reason[:100]}...")
    else:
        log_claude("HOLD signal - No clear setup.")

def log_trade_execution(result):
    if result.get("success"):
        log_trade(f"Trade executed! Ticket: {result.get('ticket')} | Entry: {result.get('entry_price')}")
    else:
        log_error(f"Trade execution failed: {result.get('error')}")

def clear_log_buffer():
    """Clears the contents of the rolling log buffer."""
    LOG_BUFFER.clear()
