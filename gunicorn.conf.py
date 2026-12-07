"""Gunicorn settings for Chitti.

IMPORTANT: exactly ONE worker. Every worker would start its own IRC
connection, so more workers means several Chittis fighting over the nickname.
Do not use --preload either: the bot thread must live inside the worker.
"""
import os

bind = f"0.0.0.0:{os.environ.get('PORT', '10000')}"
workers = 1
worker_class = "gthread"
threads = 4
timeout = 120
graceful_timeout = 20
keepalive = 5
accesslog = None          # UptimeRobot pings would flood the log
errorlog = "-"
loglevel = os.environ.get("LOG_LEVEL", "info").lower()
