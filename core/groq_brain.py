import os
import json
import re
import numpy as np
import pandas as pd
from datetime import datetime, date
from groq import Groq
import config
from utils.logger import log_error, log_info, log_warning
from strategy.system_prompt import AURUM_SYSTEM_PROMPT, AURUM_CHAT_SYSTEM_PROMPT
try:
    from strategy.aurum_ai import AurumAI, run_aurum_analysis
except Exception:
    AurumAI = None
    run_aurum_analysis = None

class AurumEncoder(json.JSONEncoder):
    """Custom JSON encoder to handle NumPy types, Pandas types, and datetimes."""
    def default(self, obj):
        if isinstance(obj, np.bool_):
            return bool(obj)
        if isinstance(obj, (np.int64, np.int32, np.int16, np.int8, np.uint8, np.uint16, np.uint32, np.uint64)):
            return int(obj)
        if isinstance(obj, (np.float64, np.float32, np.float16)):
            return float(obj)
        if isinstance(obj, np.ndarray):
            return obj.tolist()
        if isinstance(obj, np.datetime64):
            return str(obj)
        if isinstance(obj, (pd.Timestamp, datetime, date)):
            return obj.isoformat()
        if hasattr(obj, 'isoformat'):
            return obj.isoformat()
        return super(AurumEncoder, self).default(obj)


def _sanitize_payload(obj):
    """
    Recursively walks the payload and converts ALL numpy scalar types to
    native Python types. This is the permanent fix for numpy bool/int/float
    serialization errors regardless of nesting depth.
    """
    if isinstance(obj, dict):
        return {k: _sanitize_payload(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_payload(i) for i in obj]
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.floating,)):
        return float(obj)
    if isinstance(obj, np.ndarray):
        return obj.tolist()
    if isinstance(obj, (pd.Timestamp,)):
        return obj.isoformat()
    return obj


def _repair_json_str(json_str: str) -> str:
    """
    Repairs common LLM JSON formatting issues:
    1. Trailing commas: removes commas before closing braces/brackets.
    2. Truncated JSON: appends missing closing braces/brackets.
    """
    json_str = json_str.strip()
    if not json_str:
        return json_str

    # Clean trailing commas in objects/arrays
    json_str = re.sub(r',\s*\}', '}', json_str)
    json_str = re.sub(r',\s*\]', ']', json_str)

    # Repair truncated JSON (unclosed braces/brackets)
    open_chars = []
    in_string = False
    escape = False

    for i, char in enumerate(json_str):
        if escape:
            escape = False
            continue
        if char == '\\':
            escape = True
            continue
        if char == '"':
            in_string = not in_string
            continue
        if not in_string:
            if char in ('{', '['):
                open_chars.append(char)
            elif char in ('}', ']'):
                if open_chars:
                    last_open = open_chars[-1]
                    if (char == '}' and last_open == '{') or (char == ']' and last_open == '['):
                        open_chars.pop()

    if in_string:
        if json_str.endswith('\\'):
            json_str = json_str[:-1]
        json_str += '"'

    # Append matching closing characters in reverse order if unclosed
    if open_chars:
        # If the string ends with a comma, strip it first to prevent trailing comma syntax errors
        if json_str.endswith(','):
            json_str = json_str[:-1].strip()
        for char in reversed(open_chars):
            if char == '{':
                json_str += '}'
            elif char == '[':
                json_str += ']'

    return json_str


# ════════════════════════════════════════════════════════════════════════════
# OLLAMA LOCAL BRAIN — deepseek-r1:1.5b fallback
# ════════════════════════════════════════════════════════════════════════════

class OllamaLocalBrain:
    """
    Local LLM fallback using Ollama (deepseek-r1:1.5b).
    Activates automatically when all Groq API attempts fail.
    Connects to Ollama's OpenAI-compatible endpoint at localhost:11434.
    """

    OLLAMA_URL = "http://localhost:11434/api/chat"
    MODEL = "deepseek-r1:1.5b"
    TIMEOUT = 150  # seconds — local model is slower

    def __init__(self):
        self._available = None  # None = untested

    def is_available(self) -> bool:
        """Check if Ollama is running and the model is loaded."""
        if self._available is False:
            return False  # Already confirmed unavailable this session
        try:
            import requests
            res = requests.get("http://localhost:11434/api/tags", timeout=3)
            if res.status_code == 200:
                models = [m.get('name', '') for m in res.json().get('models', [])]
                self._available = any(self.MODEL.split(':')[0] in m for m in models)
                if not self._available:
                    log_warning(f"Ollama is running but model '{self.MODEL}' not found. Run: ollama pull {self.MODEL}")
                return self._available
        except Exception:
            pass
        self._available = False
        return False

    def analyze(self, payload: dict, system_prompt: str) -> dict:
        """
        Sends market data to local deepseek-r1:1.5b via Ollama.
        Returns parsed decision dict or HOLD on failure.
        """
        import requests

        try:
            # Compact the payload — deepseek-r1:1.5b has limited context (4K)
            # Only send the most critical SMC fields
            compact = {
                "symbol":     payload.get("symbol"),
                "smc":        payload.get("smc_intelligence", {}),
                "account":    payload.get("account", {}),
                "open_pos":   payload.get("open_positions", []),
                "candles_h1": payload.get("candles", {}).get("h1", [])[-5:],
                "candles_m5": payload.get("candles", {}).get("m5", [])[-8:],
                "news":       payload.get("market_context", {}).get("news_intelligence", {}),
                "dxy":        payload.get("market_context", {}).get("dxy", {}),
            }

            # Sanitize + encode with AurumEncoder (same protection as Groq path)
            compact = _sanitize_payload(compact)
            user_msg = (
                f"Market Data: {json.dumps(compact, cls=AurumEncoder)}\n"
                "Respond with ONLY a JSON object: "
                '{"decision":"BUY|SELL|HOLD","entry":0,"sl":0,"tp":0,'
                '"reasoning_summary":"...","open_position_actions":{}}'
            )

            body = {
                "model": self.MODEL,
                "messages": [
                    {"role": "system", "content": system_prompt[:3000]},  # Trim for small model
                    {"role": "user",   "content": user_msg}
                ],
                "stream": False,
                "options": {
                    "temperature": 0.2,
                    "num_predict": 512,
                    "top_p": 0.9
                }
            }

            log_info(f"🤖 [Ollama] Sending to {self.MODEL}...")
            res = requests.post(self.OLLAMA_URL, json=body, timeout=self.TIMEOUT)
            res.raise_for_status()

            # Guard against empty / non-JSON body (happens when model is still loading)
            raw_body = res.text.strip()
            if not raw_body:
                raise ValueError("Ollama returned an empty response body — model may still be loading.")

            try:
                resp_json = res.json()
            except Exception as json_err:
                raise ValueError(
                    f"Ollama response is not valid JSON: {json_err}. "
                    f"Raw body (first 200 chars): {raw_body[:200]!r}"
                )

            # Handle Ollama "model still loading" edge-case
            if resp_json.get("done_reason") == "load" or not resp_json.get("done", True):
                raise ValueError(
                    f"Ollama model '{self.MODEL}' is still loading (done_reason='load'). "
                    "Will retry next cycle."
                )

            text = resp_json.get("message", {}).get("content", "").strip()
            if not text:
                raise ValueError(
                    f"Ollama returned an empty 'content' field. "
                    f"Full response: {raw_body[:300]!r}"
                )

            # Strip <think>...</think> tags (deepseek-r1 outputs chain-of-thought)
            text = re.sub(r'<think>.*?</think>', '', text, flags=re.DOTALL).strip()

            # Extract JSON
            json_match = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', text, re.DOTALL)
            if json_match:
                json_str = json_match.group(1)
            else:
                start = text.find('{')
                end = text.rfind('}')
                json_str = text[start:end+1] if start != -1 and end != -1 else text

            data = json.loads(json_str)
            if data.get("decision") not in ["BUY", "SELL"]:
                data["decision"] = "HOLD"
            if "open_position_actions" not in data:
                data["open_position_actions"] = {}
            data["_source"] = f"ollama:{self.MODEL}"

            log_info(f"🤖 [Ollama] Decision: {data.get('decision')} — {data.get('reasoning_summary', '')[:80]}")
            return data

        except Exception as e:
            log_error(f"[Ollama] Fallback failed: {e}")
            return {
                "decision": "HOLD",
                "open_position_actions": {},
                "reasoning_summary": f"Ollama fallback error: {e}",
                "_source": "ollama:failed"
            }

def _count_tokens(text: str) -> int:
    try:
        # pyrefly: ignore [missing-import]
        import tiktoken
        encoding = tiktoken.get_encoding("cl100k_base")
        return len(encoding.encode(text))
    except Exception:
        return len(text) // 4

class GroqBrain:
    """
    Restored Groq AI Engine for high-speed cloud analysis with Multi-API Rotation.
    """
    def __init__(self):
        keys_str = os.getenv("GROQ_API_KEYS")
        if keys_str:
            self.api_keys = [k.strip() for k in keys_str.split(",") if k.strip()]
        else:
            single_key = os.getenv("GROQ_API_KEY")
            self.api_keys = [single_key] if single_key else []

        if not self.api_keys:
            log_info("Groq API keys missing. Primary GroqBrain disabled — will use Ollama fallback only.")
            self.clients = []
            self.current_client_idx = 0
        else:
            self.clients = [Groq(api_key=key) for key in self.api_keys]
            self.current_client_idx = 0
            log_info(f"Groq AI Engine Initialized with {len(self.clients)} API key(s).")

        # Ollama local fallback — always instantiated, checked lazily
        self._ollama = OllamaLocalBrain()
        log_info(f"🤖 Ollama fallback registered ({OllamaLocalBrain.MODEL} @ localhost:11434)")

    @property
    def client(self):
        if not self.clients:
            return None
        return self.clients[self.current_client_idx]

    def _rotate_client(self):
        if len(self.clients) > 1:
            self.current_client_idx = (self.current_client_idx + 1) % len(self.clients)
            log_info(f"🔄 Rotated to Groq API key #{self.current_client_idx + 1}")

    def build_market_payload(self, account_info, price_data, indicators, news, events, dxy, open_positions, todays_trades, focus_mode="NORMAL", compliance_report=None, news_context=None) -> dict:
        """
        Builds compact market intelligence payload for AI analysis.
        Optimized for Groq 12K TPM limit.
        """
        def slim_ohlcv(df, n=5):
            """Compact OHLCV: [O, H, L, C] only — no timestamps."""
            if df is None or df.empty: return []
            return [[round(v, 1) for v in row[1:5]]
                    for row in df.tail(n).values.tolist()]

        # ── Core SMC fields ──
        killzone = indicators.get('killzone', {})
        pd_zone = indicators.get('premium_discount', {})
        ote_zone = indicators.get('ote_zone', {})
        displacement = indicators.get('displacement', {})
        daily_bias = indicators.get('daily_bias', {})
        liq_pools = indicators.get('liquidity_pools', {})

        # ── SMC multi-TF (only essential booleans) ──
        def _smc_tf(key):
            s = indicators.get(key, {})
            d = {"t": s.get('trend', 'N'), "bos": s.get('bos', False), "choch": s.get('choch', False)}
            if s.get('buy_sweep'): d["bs"] = True
            if s.get('sell_sweep'): d["ss"] = True
            if s.get('buy_fvg_retest'): d["bfr"] = True
            if s.get('sell_fvg_retest'): d["sfr"] = True
            if s.get('buy_ob_retest'): d["bor"] = True
            if s.get('sell_ob_retest'): d["sor"] = True
            # Include first OB/FVG only (price level matters)
            obs = s.get('order_blocks', [])
            fvgs = s.get('unmitigated_fvgs', [])
            if obs: d["ob"] = obs[0]
            if fvgs: d["fvg"] = fvgs[0]
            return d

        # ── Minimal pruned indicators (keep only what smc_summary doesn't cover) ──
        _skip_keys = {
            "heikin_ashi_h1", "ichimoku", "donchian_h1",
            "smc_m1", "smc_m5", "smc_m10", "smc_m15", "smc_h1",
            "killzone", "premium_discount", "ote_zone",
            "equal_highs", "equal_lows", "displacement",
            "daily_bias", "market_maker_phase", "liquidity_pools",
            "symbol",  # already top-level
        }
        pruned = {k: v for k, v in indicators.items() if k not in _skip_keys}

        # ── Compact open positions (only essential fields) ──
        slim_positions = []
        for p in (open_positions or []):
            slim_positions.append({
                "ticket": p.get("ticket"),
                "type": p.get("type"),
                "lots": p.get("lots"),
                "price": p.get("price_open", p.get("price")),
                "sl": p.get("sl"),
                "tp": p.get("tp"),
                "pnl": round(p.get("profit", 0), 2),
            })

        # ── Compact news (title only, max 2) ──
        slim_news = [n.get("title", n.get("headline", ""))[:80] for n in (news or [])[:2]]

        # Load past trades from trade_log.json to let AI learn from them
        past_trades = []
        try:
            log_path = os.path.join(config.DATA_DIR, "trade_log.json")
            if os.path.exists(log_path):
                with open(log_path, "r") as f:
                    all_trades = json.load(f)
                closed_trades = [t for t in all_trades if t.get("status") == "CLOSED"]
                for t in closed_trades[-10:]:
                    past_trades.append({
                        "ticket": t.get("ticket"),
                        "symbol": t.get("symbol"),
                        "dir": t.get("direction"),
                        "pnl": round(t.get("profit", 0.0), 2),
                        "reason": t.get("exit_reason", "SL/TP"),
                        "lots": t.get("lots")
                    })
        except Exception:
            pass

        payload = {
            "sym": indicators.get("symbol", "XAUUSD"),
            "mode": focus_mode,
            "acct": {
                "bal": round(account_info.get("balance", 0), 1) if account_info else 0,
                "eq": round(account_info.get("equity", 0), 1) if account_info else 0,
                "pnl": round(account_info.get("profit", 0), 2) if account_info else 0,
                "comp": compliance_report or {}
            },
            "pos": slim_positions,
            "trades": todays_trades[-5:] if todays_trades else [],
            "past_trades_history": past_trades,
            "smc": {
                "kz": {"z": killzone.get('zone', '?'), "on": killzone.get('active', False)},
                "pd": {"z": pd_zone.get('zone', '?'), "f50": pd_zone.get('fib_50', 0)},
                "ote": {
                    "on": ote_zone.get('active', False),
                    "buy": ote_zone.get('in_buy_ote', False),
                    "sell": ote_zone.get('in_sell_ote', False),
                    "sh": ote_zone.get('swing_high', 0),
                    "sl": ote_zone.get('swing_low', 0),
                },
                "disp": {"on": displacement.get('detected', False), "dir": displacement.get('direction', 'NONE')},
                "bias": {"b": daily_bias.get('bias', 'NEUTRAL'), "ph": daily_bias.get('phase', '?'), "judas": daily_bias.get('judas_detected', False)},
                "liq": {"bsl": liq_pools.get('nearest_bsl', 0), "ssl": liq_pools.get('nearest_ssl', 0)},
                "h1": _smc_tf('smc_h1'),
                "m15": _smc_tf('smc_m15'),
                "m5": _smc_tf('smc_m5'),
                "m1": _smc_tf('smc_m1'),
            },
            "ctx": {
                "dxy": dxy,
                "news": slim_news,
                "cal": [e.get('event', '')[:60] for e in (events or [])[:3]],
                "news_intel": news_context.get('overall_bias', 'NEUTRAL') if news_context else 'N/A',
                "ind": pruned
            },
            "c": {
                "D": slim_ohlcv(price_data.get("daily"), n=2),
                "H4": slim_ohlcv(price_data.get("h4"), n=3),
                "H1": slim_ohlcv(price_data.get("h1"), n=5),
                "M15": slim_ohlcv(price_data.get("m15"), n=5),
                "M5": slim_ohlcv(price_data.get("m5"), n=8),
                "M1": slim_ohlcv(price_data.get("m1"), n=10)
            }
        }
        return payload

    # Token budget: Groq free tier = 12K TPM. Reserve ~1K for response.
    MAX_PROMPT_TOKENS = 10000

    def _auto_api_allowed(self, purpose: str = "auto") -> bool:
        """
        Token saver: while FX/gold market is closed, block ALL automatic Groq calls.
        User Telegram chat is the only allowed consumer when closed (purpose='chat').
        """
        if purpose == "chat":
            return True
        try:
            from core.session_manager import SessionManager
            if not SessionManager().is_market_open():
                log_info(
                    f"⏸ Groq '{purpose}' skipped — market closed (no auto token use). "
                    f"API only on Telegram questions."
                )
                return False
        except Exception as e:
            log_warning(f"Market-open check failed ({e}); allowing API call.")
        return True

    def analyze(self, payload) -> dict:
        if not self._auto_api_allowed("analyze"):
            return {
                "decision": "HOLD",
                "open_position_actions": {},
                "reasoning_summary": "Market closed — auto AI analysis paused to save tokens. Ask on Telegram for a briefing.",
            }
        # ── Sanitize payload first to prevent numpy serialization errors ──
        payload = _sanitize_payload(payload)

        system_prompt = AURUM_SYSTEM_PROMPT
        payload_json = json.dumps(payload, cls=AurumEncoder, separators=(',', ':'))

        # ── Token budget guard: auto-trim if too large ──
        total_est = _count_tokens(system_prompt) + _count_tokens(payload_json) + 1024  # +response budget
        if total_est > self.MAX_PROMPT_TOKENS:
            log_warning(f"⚠️ Prompt ~{total_est} tokens > {self.MAX_PROMPT_TOKENS} limit. Trimming candles & indicators...")
            # Aggressively trim candle data
            if "c" in payload:
                for tf in ["M1", "M15", "D"]:
                    if tf in payload["c"]:
                        payload["c"][tf] = payload["c"][tf][-3:]
            # Drop pruned indicators entirely if still over
            if "ctx" in payload and "ind" in payload["ctx"]:
                payload["ctx"]["ind"] = {}
            payload_json = json.dumps(payload, cls=AurumEncoder, separators=(',', ':'))
            total_est = _count_tokens(system_prompt) + _count_tokens(payload_json) + 1024
            log_info(f"📊 Post-trim prompt: ~{total_est} tokens")

        user_message = f"{payload_json}\nJSON only."
        model_to_use = config.GROQ_MODEL
        log_info(f"📊 Groq prompt: ~{_count_tokens(system_prompt) + _count_tokens(user_message)} tokens (system+user)")

        # Rotate before starting to balance load
        self._rotate_client()

        last_error = None
        max_attempts = max(2, len(self.clients)) if self.clients else 0

        # ── Primary: Try all Groq API keys ──
        for attempt in range(max_attempts):
            try:
                if not self.client:
                    break

                completion = self.client.chat.completions.create(
                    model=model_to_use,
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user",   "content": user_message}
                    ],
                    temperature=0.3,
                    max_completion_tokens=config.GROQ_MAX_TOKENS,
                    top_p=0.9,
                    stream=False
                )

                text_response = completion.choices[0].message.content.strip()

                # Strip chain-of-thought tags
                text_response = re.sub(r'<think>.*?(</think>|$)', '', text_response, flags=re.DOTALL).strip()

                json_match = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', text_response, re.DOTALL)
                if json_match:
                    json_str = json_match.group(1)
                else:
                    start = text_response.find('{')
                    end   = text_response.rfind('}')
                    json_str = text_response[start:end+1] if start != -1 and end != -1 else text_response

                if not json_str:
                    raise ValueError("Empty response from Groq.")

                data = json.loads(_repair_json_str(json_str))
                if data.get("decision") not in ["BUY", "SELL"]:
                    data["decision"] = "HOLD"
                if "open_position_actions" not in data:
                    data["open_position_actions"] = {}
                data["_source"] = f"groq:{model_to_use}"
                return data

            except Exception as e:
                last_error = e
                log_error(f"Groq Analysis Error (Attempt {attempt+1}/{max_attempts}): {e}")
                # Log raw LLM response to diagnose JSON parsing errors
                try:
                    log_error(f"Raw Text Response from LLM (length {len(text_response)}):\n{text_response}")
                    log_error(f"Extracted JSON String (length {len(json_str)}):\n{json_str}")
                except NameError:
                    pass
                if "429" in str(e) or "rate_limit" in str(e).lower():
                    log_warning("⚠️ Rate limit reached. Rotating to next Groq API key...")
                    self._rotate_client()

        # ── Fallback: Ollama deepseek-r1:1.5b ──
        log_warning(f"⚠️ All {max_attempts} Groq attempts failed. Falling back to Ollama ({OllamaLocalBrain.MODEL})...")
        if self._ollama.is_available():
            return self._ollama.analyze(payload, system_prompt)
        else:
            log_error("Ollama fallback unavailable. Make sure 'ollama serve' is running.")
            return {
                "decision": "HOLD",
                "open_position_actions": {},
                "reasoning_summary": f"All AI sources failed. Last Groq error: {last_error}. Ollama not reachable."
            }

    def analyze_upcoming_news_event(self, event: dict) -> str:
        """
        Per-event analysis for T-5 Telegram alerts: gold bias, reasoning, expected target.
        Returns short plain text (no HTML).
        """
        if not self._auto_api_allowed("news_event"):
            return ""
        if not self.clients and not (hasattr(self, "_ollama") and self._ollama.is_available()):
            return ""

        prompt = f"""You are a senior gold (XAUUSD) macro desk analyst.
In 4-6 short sentences, analyze this UPCOMING economic release for gold:

Event: {event.get('event_name')}
Currency: {event.get('currency')}
Impact: {event.get('impact')}
Forecast: {event.get('forecast')} | Previous: {event.get('previous')}
Rule-based gold bias: {event.get('pre_release_gold_bias')}
Rule-based direction: {event.get('pre_release_trade_direction')}
Rule reasoning: {event.get('pre_release_reasoning')}

Cover: (1) what the number means for USD/rates, (2) gold bias BUY/SELL/HOLD,
(3) expected gold move magnitude in points, (4) key risk if data surprises.
Be specific and actionable. No markdown headers."""

        self._rotate_client()
        for attempt in range(max(2, len(self.clients) if self.clients else 1)):
            try:
                if not self.clients:
                    break
                completion = self.client.chat.completions.create(
                    model=config.GROQ_MODEL,
                    messages=[{"role": "user", "content": prompt}],
                    temperature=0.25,
                    max_completion_tokens=350,
                )
                text = completion.choices[0].message.content.strip()
                text = re.sub(r"<think>.*?(</think>|$)", "", text, flags=re.DOTALL).strip()
                return text[:900]
            except Exception as e:
                log_warning(f"analyze_upcoming_news_event failed attempt {attempt+1}: {e}")
                self._rotate_client()
        return ""

    def analyze_news(self, news_context: dict) -> str:
        """
        Uses Groq (or Ollama fallback) to analyze the gathered economic and geopolitical news
        and provide a concise trading bias and actionable insights for Gold.
        """
        if not self._auto_api_allowed("analyze_news"):
            return "Market closed — background AI news analysis paused (token saver)."
        if not self.clients:
            # Try Ollama fallback
            if self._ollama.is_available():
                return "Ollama fallback: news analysis not fully implemented."
            return "No AI clients available for news analysis."

        # Build a compact prompt of the news context
        upcoming = news_context.get("upcoming_high_impact", [])
        geo = news_context.get("geopolitical_risk", {})
        recent = news_context.get("recent_surprises", [])
        headlines = (news_context.get("gdelt_headlines", []) + news_context.get("rss_headlines", []))[:6]

        upcoming_str = "\n".join([f"- {e['event']} ({e['minutes_away']}m away)" for e in upcoming]) if upcoming else "None"
        recent_str = "\n".join([f"- {s['event']}: Surprise={s['surprise']}, Gold Impact={s['gold_direction']}" for s in recent]) if recent else "None"
        headlines_str = "\n".join([f"- {h.get('headline', h.get('title', ''))} (Source: {h.get('source', '')})" for h in headlines]) if headlines else "None"

        prompt = f"""You are the lead macro analyst for an elite Gold trading desk.
Analyze the following news context, determine the overall macro bias for Gold (BULLISH, BEARISH, or NEUTRAL), and provide a brief summary.

[Upcoming High Impact Economic Events]
{upcoming_str}

[Recent Economic Surprises]
{recent_str}

[Geopolitical Risk Status]
Status: {geo.get('status', 'LOW')} (Score: {geo.get('score', 0)}/100)
Description: {geo.get('description', '')}

[Recent Headlines]
{headlines_str}

You MUST format your output exactly as follows:
OVERALL BIAS: [BULLISH, BEARISH, or NEUTRAL]
[Your 2-3 sentences of brief, actionable macro and geopolitical analysis detailing why, and what key levels or events traders should watch.]
"""

        self._rotate_client()
        for attempt in range(max(2, len(self.clients))):
            try:
                completion = self.client.chat.completions.create(
                    model=config.GROQ_MODEL,
                    messages=[{"role": "user", "content": prompt}],
                    temperature=0.3,
                    max_completion_tokens=500
                )
                text_response = completion.choices[0].message.content.strip()
                # Clean think tags if any
                text_response = re.sub(r'<think>.*?(</think>|$)', '', text_response, flags=re.DOTALL).strip()
                return text_response
            except Exception as e:
                log_warning(f"Failed to analyze news context on attempt {attempt+1}: {e}")
                self._rotate_client()

        # Fallback to local Ollama if available
        if self._ollama.is_available():
            try:
                import requests
                # simplified prompt for deepseek-r1:1.5b
                body = {
                    "model": self._ollama.MODEL,
                    "messages": [
                        {"role": "user", "content": f"Analyze this news, determine overall Gold bias (BULLISH, BEARISH, or NEUTRAL), and summarize gold trading impact in 3 lines. Start your response with 'OVERALL BIAS: [BIAS]' then the summary. Data:\n{upcoming_str}\n{headlines_str}"}
                    ],
                    "stream": False,
                    "options": {"temperature": 0.3, "num_predict": 200}
                }
                res = requests.post(self._ollama.OLLAMA_URL, json=body, timeout=30)
                res.raise_for_status()
                text = res.json().get("message", {}).get("content", "").strip()
                text = re.sub(r'<think>.*?</think>', '', text, flags=re.DOTALL).strip()
                return text
            except Exception as e:
                return f"OVERALL BIAS: NEUTRAL\nLocal news analysis failed: {e}"

        return "OVERALL BIAS: NEUTRAL\nGeopolitical/Economic news analyzed. Market bias is mixed. Monitor upcoming high impact events closely."

    def analyze_geopolitical_tweet(self, tweet_text: str, author: str) -> dict:
        if not self._auto_api_allowed("twitter"):
            return {"impact": "LOW", "decision": "HOLD", "reasoning": "Market closed — tweet AI paused (token saver)."}

        """Analyzes a single tweet to determine its immediate geopolitical/economic impact on Gold."""
        if not self.client:
            return {"impact": "LOW", "decision": "HOLD", "reasoning": "Groq not available"}

        prompt = f"""You are the geopolitical intelligence unit of an autonomous Gold trading system.
            Evaluate the following tweet from @{author} for its immediate impact on Gold (XAUUSD), USD, or Oil.

            Tweet: "{tweet_text}"

            Rules:
            1. "HIGH" impact means war declarations, major policy shifts, unexpected rate changes, or extreme geopolitical tension.
            2. "BULLISH" for Gold = War, inflation, weak USD, crisis.
            3. "BEARISH" for Gold = Peace deals, strong USD, rate hikes.
            4. If the impact is not immediate or significant, set impact to "LOW" and decision to "HOLD".

Output JSON exactly in this format:
{{
    "impact": "HIGH | MEDIUM | LOW",
    "decision": "BUY | SELL | HOLD",
    "reasoning": "Brief explanation of the effect on Gold"
}}"""

        self._rotate_client()
        for attempt in range(max(2, len(self.clients))):
            try:
                completion = self.client.chat.completions.create(
                    model=config.GROQ_MODEL,
                    messages=[{"role": "user", "content": prompt}],
                    temperature=0.2,
                    max_completion_tokens=500
                )
                
                text_response = completion.choices[0].message.content.strip()
                text_response = re.sub(r'<think>.*?(</think>|$)', '', text_response, flags=re.DOTALL).strip()
                
                json_match = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', text_response, re.DOTALL)
                if json_match:
                    json_str = json_match.group(1)
                else:
                    start = text_response.find('{')
                    end = text_response.rfind('}')
                    if start != -1 and end != -1:
                        json_str = text_response[start:end+1]
                    else:
                        json_str = text_response

                return json.loads(_repair_json_str(json_str))
            except Exception as e:
                log_warning(f"Failed to analyze tweet on attempt {attempt+1}: {e}")
                self._rotate_client()
                
        return {"impact": "LOW", "decision": "HOLD", "reasoning": "Analysis failed"}

    def chat(self, user_message: str, context: dict) -> dict:
        if not self.client:
            return {
                "reply": "⚠️ Groq API key is missing. Chat is disabled.",
                "trigger_analysis": False,
                "action_to_take": "NONE"
            }

        system_prompt = AURUM_CHAT_SYSTEM_PROMPT.format(context_json=json.dumps(context, indent=2, cls=AurumEncoder))
        
        # Rotate before starting to balance load
        self._rotate_client()
        
        max_attempts = max(2, len(self.clients))
        for attempt in range(max_attempts):
            try:
                completion = self.client.chat.completions.create(
                    model=config.GROQ_MODEL,
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": user_message}
                    ],
                    temperature=0.5,
                    max_completion_tokens=config.GROQ_MAX_TOKENS,
                    top_p=0.9,
                    stream=False
                )
                
                text_response = completion.choices[0].message.content.strip()
                
                # Clean and parse JSON
                text_response = re.sub(r'<think>.*?(</think>|$)', '', text_response, flags=re.DOTALL).strip()
                
                json_match = re.search(r'```(?:json)?\s*(\{.*?\})\s*```', text_response, re.DOTALL)
                if json_match:
                    json_str = json_match.group(1)
                else:
                    start = text_response.find('{')
                    end = text_response.rfind('}')
                    if start != -1 and end != -1:
                        json_str = text_response[start:end+1]
                    else:
                        json_str = text_response

                data = json.loads(_repair_json_str(json_str))
                return {
                    "reply": data.get("reply", "No response received from AI."),
                    "trigger_analysis": bool(data.get("trigger_analysis", False)),
                    "action_to_take": data.get("action_to_take", "NONE").upper(),
                    "order_type": data.get("order_type", "MARKET").upper(),
                    "entry_price": data.get("entry_price"),
                    "modify_details": data.get("modify_details", [])
                }
            except Exception as e:
                log_error(f"Groq Chat Error (Attempt {attempt+1}/{max_attempts}): {e}")
                
                # If rate limited, rotate immediately and try again
                if "429" in str(e) or "rate_limit" in str(e).lower():
                    log_warning("⚠️ Rate limit reached. Rotating to next API key...")
                    self._rotate_client()
                    
                if attempt == max_attempts - 1:
                    return {
                        "reply": f"⚠️ Sorry, I encountered an error while processing your request: <code>{str(e)}</code>",
                        "trigger_analysis": False,
                        "action_to_take": "NONE"
                    }
        
        return {
            "reply": "⚠️ Sorry, I could not generate a response. Please try again.",
            "trigger_analysis": False,
            "action_to_take": "NONE"
        }

    def validate_response(self, response) -> bool:
        try:
            if not isinstance(response, dict): return False
            if "decision" not in response: return False
            if response["decision"] in ["BUY", "SELL"]:
                td = response.get("trade_details", {}) or response.get("trade_setup", {})
                if not (td.get("entry") or td.get("entry_price")): return False
            return True
        except:
            return False

    def analyze_aurum_spec(self, spec_input: dict) -> dict:
        """
        Use the pure-Python AURUM-AI implementation (follows full user-provided spec exactly).
        Input must follow SECTION 9 format.
        Output follows SECTION 7 mandated JSON exactly.
        Falls back gracefully.
        """
        if run_aurum_analysis is not None:
            try:
                result = run_aurum_analysis(spec_input)
                result["_source"] = "aurum_pure_python"
                return result
            except Exception as e:
                log_error(f"Aurum pure python analysis failed: {e}")

        # Fallback to legacy path (will likely produce HOLD)
        log_warning("Pure AURUM-AI unavailable, falling back to legacy analyze()")
        return self.analyze(spec_input)
