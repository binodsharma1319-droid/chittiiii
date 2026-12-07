"""Web entry point: a tiny Flask app (for Render and UptimeRobot) that also
starts the IRC bot in a background thread.

Run in production with:   gunicorn app:app -c gunicorn.conf.py
Run locally with:         python app.py
"""
from __future__ import annotations

import asyncio
import atexit
import logging
import os
import threading

from dotenv import load_dotenv
from flask import Flask, jsonify

load_dotenv()

from bot import ChittiBot          # noqa: E402
from config import Config          # noqa: E402
from storage import Storage        # noqa: E402

cfg = Config.from_env()
logging.basicConfig(level=getattr(logging, cfg.log_level, logging.INFO),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)   # keeps request URLs out of logs
log = logging.getLogger("chitti.app")

storage = Storage(cfg.data_dir, cfg.database_url, cfg.default_active_channels)
bot = ChittiBot(cfg, storage)
app = Flask(__name__)

_thread_lock = threading.Lock()
_bot_thread = None


def _run_bot() -> None:
    while True:
        try:
            asyncio.run(bot.run_forever())
            return                                   # clean stop
        except Exception:
            log.exception("Bot loop crashed, restarting it in 10 seconds")
            threading.Event().wait(10)


def start_bot() -> None:
    """Start the IRC bot once per process."""
    global _bot_thread
    with _thread_lock:
        if _bot_thread is not None and _bot_thread.is_alive():
            return
        if not cfg.ai_api_key or cfg.ai_api_key == "YOUR_API_KEY_HERE":
            log.warning("AI_API_KEY is not set: Chitti will only say its fallback line.")
        if not cfg.irc_password:
            log.warning("IRC_SERVER_PASSWORD is not set: connecting without a server password.")
        log.info("Settings storage: %s", storage.backend)
        _bot_thread = threading.Thread(target=_run_bot, name="chitti-irc", daemon=True)
        _bot_thread.start()
        atexit.register(bot.stop)


@app.get("/")
def index():
    return "Chitti IRC Bot is running.", 200, {"Content-Type": "text/plain; charset=utf-8"}


@app.get("/health")
def health():
    # Always 200 while the web app is alive, so UptimeRobot keeps the service
    # awake even while the bot is busy reconnecting to IRC. "bot_connected"
    # tells you the IRC state.
    return jsonify(bot.health()), 200


@app.get("/ping")
def ping():
    return "pong", 200, {"Content-Type": "text/plain; charset=utf-8"}


if os.environ.get("CHITTI_DISABLE_BOT") != "1":
    start_bot()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "10000")))
