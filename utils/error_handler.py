import traceback
import sys
from utils.logger import log_error

def handle_exception(e, context="Global"):
    """
    Global error handler to ensure the system doesn't crash silently.
    """
    error_msg = f"[{context}] Exception: {str(e)}\n{traceback.format_exc()}"
    log_error(error_msg)
    
    # We could trigger Telegram alert here if we wanted to
    return error_msg
