import os
import time
import threading
from datetime import datetime
import config
from core.session_manager import SessionManager
from utils.logger import log_info, log_error, log_warning, log_success

try:
    from x_twitter_scraper import XTwitterScraper
    HAS_TWITTER_SDK = True
except ImportError:
    HAS_TWITTER_SDK = False

class TwitterMonitor:
    def __init__(self, groq_brain, on_trade_signal_callback):
        self.groq_brain = groq_brain
        self.on_trade_signal = on_trade_signal_callback
        self.is_running = False
        self.seen_tweets = set()
        self.session = SessionManager()
        
        self.api_key = os.environ.get("X_TWITTER_SCRAPER_API_KEY")
        self.client = None

        if config.TWITTER_MONITOR_ENABLED:
            if not HAS_TWITTER_SDK:
                log_warning("x_twitter_scraper package is missing. Please run: pip install x_twitter_scraper")
            elif not self.api_key:
                log_warning("X_TWITTER_SCRAPER_API_KEY not found in .env. Twitter monitoring disabled.")
            else:
                try:
                    self.client = XTwitterScraper(api_key=self.api_key)
                    log_success("X (Twitter) Monitoring Engine initialized.")
                except Exception as e:
                    log_error(f"Failed to initialize XTwitterScraper: {e}")

    def start(self):
        if not self.client or not config.TWITTER_MONITOR_ENABLED:
            return
            
        self.is_running = True
        thread = threading.Thread(target=self._monitor_loop, daemon=True)
        thread.start()
        log_info(f"Started Twitter monitoring for accounts: {', '.join(config.TWITTER_TARGET_ACCOUNTS)}")

    def stop(self):
        self.is_running = False

    def _monitor_loop(self):
        accounts = config.TWITTER_TARGET_ACCOUNTS
        if not accounts:
            return
            
        query = " OR ".join([f"from:{acc}" for acc in accounts])
        logged_closed = False

        # Initial fetch only when market is open (saves X API when closed)
        if self.session.is_market_open():
            try:
                initial_tweets = self.client.x.tweets.search(q=query, limit=20)
                if hasattr(initial_tweets, 'tweets'):
                    for t in initial_tweets.tweets:
                        if t and hasattr(t, 'id'):
                            self.seen_tweets.add(t.id)
            except Exception as e:
                log_warning(f"Initial Twitter fetch failed (might be rate limit or auth): {e}")

        while self.is_running:
            # Token saver: no X API + no Groq tweet analysis while market closed
            if not self.session.is_market_open():
                if not logged_closed:
                    log_info("⏸ Twitter monitor paused (market closed) — no API tokens.")
                    logged_closed = True
                for _ in range(60):
                    if not self.is_running or self.session.is_market_open():
                        break
                    time.sleep(1)
                continue
            logged_closed = False

            time.sleep(config.TWITTER_POLL_INTERVAL_SECONDS)
            if not self.is_running or not self.session.is_market_open():
                continue
            try:
                # Fetch latest tweets
                res = self.client.x.tweets.search(q=query, limit=10)
                tweets = getattr(res, "tweets", []) if res else []

                for tweet in reversed(tweets): # Process oldest first
                    if not tweet or not hasattr(tweet, 'id') or tweet.id in self.seen_tweets:
                        continue

                    self.seen_tweets.add(tweet.id)
                    author = getattr(tweet.user, 'screen_name', 'Unknown') if tweet.user else "Unknown"
                    text = getattr(tweet, 'text', '') or ''

                    if text:  # Only process if we have text
                        log_info(f"New Geopolitical Tweet from @{author}: {text[:50]}...")

                        # AI Sentiment Analysis
                        analysis = self.groq_brain.analyze_geopolitical_tweet(text, author)

                        if analysis.get("impact") == "HIGH" and analysis.get("decision") in ["BUY", "SELL"]:
                            log_success(f"🚨 HIGH IMPACT TWEET DETECTED: {analysis.get('decision')} GOLD")
                            log_info(f"Reasoning: {analysis.get('reasoning')}")

                            # Trigger trade execution callback
                            self.on_trade_signal({
                                "source": f"Twitter: @{author}",
                                "decision": analysis.get("decision"),
                                "reasoning": analysis.get("reasoning"),
                                "tweet_text": text
                            })

            except Exception as e:
                # Handle API rate limits, connection errors, etc. without crashing the thread
                err_msg = str(e)
                if "429" in err_msg or "RateLimit" in err_msg:
                    log_warning("Twitter API Rate Limit hit. Backing off for 5 minutes...")
                    time.sleep(300)
                else:
                    log_error(f"Twitter monitoring error: {e}")
