"""Chitti - the IRC side.

A small, careful asyncio implementation of the IRC client protocol (no heavy
framework), so reconnects, flood control and timing are fully under our
control and nothing ever blocks the event loop.
"""
from __future__ import annotations

import asyncio
import fnmatch
import logging
import random
import re
import ssl
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, Dict, List, Optional, Set, Tuple

from ai import AIClient, AIError
from brain import (AbuseHinter, MentionDetector, build_prompts, irc_lower, looks_like_game,
                   looks_like_question, normalize, parse_reply, sanitize_reply,
                   strip_formatting)
from config import AI_FALLBACK_MESSAGE, DEFAULT_PERSONALITY, WELCOME_MESSAGES, Config
from memory import ConversationMemory

log = logging.getLogger("chitti.bot")

ADMIN_COMMANDS = {"!activate", "!deactivate", "!channels", "!actas", "!status"}
PUBLIC_COMMANDS = {"!help"}
PRIORITY = {"strong": 3, "soft": 2, "followup": 2, "abuse": 1, "question": 1, "chime": 0}
CHANNEL_RE = re.compile(r"^[#&][^\s,\x07:]{1,49}$")
MAX_PERSONA_CHARS = 500


def parse_line(line: str) -> Tuple[str, str, List[str]]:
    """Split a raw IRC line into (prefix, COMMAND, params)."""
    if line.startswith("@"):                      # IRCv3 tags - not needed
        line = line.split(" ", 1)[1] if " " in line else ""
    prefix = ""
    if line.startswith(":"):
        prefix, _, line = line[1:].partition(" ")
    trailing = None
    if " :" in line:
        line, trailing = line.split(" :", 1)
    elif line.startswith(":"):
        line, trailing = "", line[1:]
    params = line.split()
    command = params.pop(0).upper() if params else ""
    if trailing is not None:
        params.append(trailing)
    return prefix, command, params


def human_duration(seconds: float) -> str:
    s = int(max(0, seconds))
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    parts = [f"{d}d" if d else "", f"{h}h" if h else "", f"{m}m" if m else "",
             f"{s}s" if not d and not h else ""]
    return " ".join(p for p in parts if p) or "0s"


@dataclass
class Candidate:
    reason: str
    nick: str
    text: str
    ts: float
    direct: bool = False
    seq: int = 0


@dataclass
class ChannelState:
    users: Set[str] = field(default_factory=set)
    pending: Optional[Candidate] = None
    worker: Optional[asyncio.Task] = None
    last_human_ts: float = 0.0
    last_bot_ts: float = 0.0
    last_warn_ts: float = 0.0
    last_fallback_ts: float = 0.0
    game_until: float = 0.0
    followup_until: float = 0.0
    followup_skips: int = 0
    seq: int = 0
    recent_ts: Deque[float] = field(default_factory=lambda: deque(maxlen=50))
    last_by_user: Dict[str, Tuple[str, float]] = field(default_factory=dict)
    replied_to: Dict[str, Deque[float]] = field(default_factory=dict)
    bot_texts: Deque[str] = field(default_factory=lambda: deque(maxlen=12))


# What NickServ (Atheme, Anope and friends) says when a password is wrong.
PASSWORD_REFUSED_HINTS = ("invalid password", "password incorrect", "incorrect password",
                          "wrong password", "authentication failed", "bad password")


class ChittiBot:
    def __init__(self, cfg: Config, storage, ai=None, clock=time.time):
        self.cfg = cfg
        self.storage = storage
        self.ai = ai or AIClient(cfg)
        self.clock = clock
        self.memory = ConversationMemory(cfg.memory_seconds, cfg.memory_max_messages, clock)
        self.abuse = AbuseHinter(cfg.abuse_hint_words)

        self.started_at = clock()
        self.connected = False
        self.connected_at: Optional[float] = None
        self.last_activity: Optional[float] = None
        self.reconnects = 0
        self.current_nick = cfg.nick
        self.joined: Set[str] = set()
        self.services_present: Optional[bool] = None

        self.active: Set[str] = {irc_lower(c) for c in storage.get_active_channels()}
        self.persona: Optional[str] = storage.get_personality()

        self._ignored = {irc_lower(n) for n in cfg.ignored_nicks}
        self._game_bots = {irc_lower(n) for n in cfg.game_bot_nicks}
        self._admins = {irc_lower(n) for n in cfg.admins}
        self._admin_accounts = {irc_lower(n) for n in (cfg.admin_accounts or cfg.admins)}
        self._welcome_channels = {irc_lower(c) for c in cfg.welcome_channels}

        self._states: Dict[str, ChannelState] = {}
        self._tasks: Set[asyncio.Task] = set()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._writer: Optional[asyncio.StreamWriter] = None
        self._send_q: Optional[asyncio.Queue] = None
        self._ai_sem: Optional[asyncio.Semaphore] = None
        self._stop_event: Optional[asyncio.Event] = None
        self._stopping = False
        self._registered = False
        self._nick_attempt = 0
        self._last_reclaim = 0.0
        self._last_identify = 0.0
        self._password_refused = False   # NickServ said the password is wrong
        self._retry_hint = 0.0
        self._whois: Dict[str, dict] = {}
        self._auth_cache: Dict[str, Tuple[str, float]] = {}
        self._welcomed: Dict[str, float] = {}
        self._join_times: Deque[float] = deque(maxlen=50)
        self._denied: Dict[str, float] = {}
        self._rebuild_detector()

    # ================================================================ helpers
    def _rebuild_detector(self) -> None:
        names = [self.cfg.nick, self.current_nick] + list(self.cfg.mention_names)
        self.detector = MentionDetector(names, self.cfg.mention_generic)

    def _state(self, channel: str) -> ChannelState:
        return self._states.setdefault(irc_lower(channel), ChannelState())

    def _is_me(self, nick: str) -> bool:
        return irc_lower(nick) == irc_lower(self.current_nick)

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.get_running_loop().create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._task_done)
        return task

    def _task_done(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and task.exception() is not None:
            log.error("Background task failed", exc_info=task.exception())

    def _desired_channels(self) -> List[str]:
        seen, out = set(), []
        for ch in list(self.cfg.channels) + sorted(self.active):
            key = irc_lower(ch)
            if key not in seen and CHANNEL_RE.match(ch):
                seen.add(key)
                out.append(key)
        return out

    def health(self) -> dict:
        now = self.clock()
        last = self.last_activity
        return {
            "status": "ok",
            "bot_connected": self.connected,
            "nickname": self.current_nick,
            "uptime": int(now - self.started_at),
            "uptime_human": human_duration(now - self.started_at),
            "active_channels": sorted(self.active),
            "joined_channels": sorted(self.joined),
            "last_irc_activity": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(last))
            if last else None,
            "seconds_since_irc_activity": int(now - last) if last else None,
            "reconnects": self.reconnects,
            "ai_configured": self.ai.status()["configured"],
        }

    # ============================================================== lifecycle
    async def run_forever(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._ai_sem = asyncio.Semaphore(self.cfg.max_concurrent_ai)
        self._stop_event = asyncio.Event()
        attempt = 0
        while not self._stopping:
            self.connected_at = None
            self._retry_hint = 0.0
            try:
                await self._session()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("IRC connection ended: %s: %s", type(exc).__name__, exc)
            if self._stopping:
                break
            # A connection that stayed up for a while resets the back-off.
            if self.connected_at and self.clock() - self.connected_at > 120:
                attempt = 0
            delay = min(self.cfg.reconnect_max_delay,
                        self.cfg.reconnect_min_delay * (2 ** attempt))
            delay = max(delay, self._retry_hint) * (1 + random.random() * 0.25)
            attempt = min(attempt + 1, 10)
            self.reconnects += 1
            log.info("Reconnecting to IRC in %.1f seconds (attempt %d)", delay, attempt)
            try:
                await asyncio.wait_for(self._stop_event.wait(), delay)
            except asyncio.TimeoutError:
                pass
        await self.ai.aclose()

    def stop(self) -> None:
        """Thread-safe shutdown request."""
        self._stopping = True
        loop = self._loop
        if loop is None or loop.is_closed():
            return

        def _do():
            try:
                self._write("QUIT :brb")
            except Exception:
                pass
            if self._stop_event:
                self._stop_event.set()
            if self._writer:
                self._writer.close()
        try:
            loop.call_soon_threadsafe(_do)
        except RuntimeError:
            pass

    async def _session(self) -> None:
        cfg = self.cfg
        ctx = None
        if cfg.irc_tls:
            ctx = ssl.create_default_context()
            if not cfg.irc_tls_verify:
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
        log.info("Connecting to %s:%d (TLS: %s)", cfg.irc_host, cfg.irc_port, cfg.irc_tls)
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(cfg.irc_host, cfg.irc_port, ssl=ctx, limit=16384),
            timeout=30)
        self._writer = writer
        self._send_q = asyncio.Queue()
        self._registered = False
        self._nick_attempt = 0
        self.current_nick = cfg.nick
        self._rebuild_detector()
        upkeep = [asyncio.create_task(self._sender()), asyncio.create_task(self._watchdog())]
        try:
            if cfg.irc_password:
                self._write(f"PASS {cfg.irc_password}")
            self._write(f"NICK {cfg.nick}")
            self._write(f"USER {cfg.username} 0 * :{cfg.realname}")
            while True:
                raw = await asyncio.wait_for(reader.readline(), timeout=cfg.ping_timeout)
                if not raw:
                    raise ConnectionError("server closed the connection")
                self.last_activity = self.clock()
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if not line:
                    continue
                try:
                    self._handle_line(line)
                except ConnectionError:
                    raise
                except Exception:
                    log.exception("Error while handling IRC line")
        finally:
            self.connected = False
            self._registered = False
            self.joined.clear()
            for task in upkeep + list(self._tasks):
                task.cancel()
            await asyncio.gather(*upkeep, return_exceptions=True)
            self._tasks.clear()
            for st in self._states.values():
                st.pending = None
                st.worker = None
                st.users.clear()
            for waiter in self._whois.values():
                if not waiter["fut"].done():
                    waiter["fut"].set_result(False)
            self._whois.clear()
            self._auth_cache.clear()
            self._writer = None
            self._send_q = None
            try:
                writer.close()
                await asyncio.wait_for(writer.wait_closed(), timeout=5)
            except Exception:
                pass
            log.info("IRC socket closed and cleaned up")

    # ================================================================ sending
    def _write(self, line: str) -> None:
        """Write one line immediately (used for PONG and registration)."""
        writer = self._writer
        if writer is None or writer.is_closing():
            return
        data = line.replace("\r", " ").replace("\n", " ").encode("utf-8")[:510]
        data = data.decode("utf-8", errors="ignore").encode("utf-8")   # no half characters
        writer.write(data + b"\r\n")

    def _raw(self, line: str) -> None:
        """Queue a line; the sender task paces output so we never flood."""
        if self._send_q is not None:
            self._send_q.put_nowait(line)

    def say(self, channel: str, text: str) -> None:
        self._raw(f"PRIVMSG {channel} :{text}")

    async def _sender(self) -> None:
        burst = max(1, self.cfg.send_burst)
        interval = max(0.0, self.cfg.send_interval)
        tokens = float(burst)
        last = time.monotonic()
        while True:
            line = await self._send_q.get()
            if interval > 0:
                now = time.monotonic()
                tokens = min(burst, tokens + (now - last) / interval)
                last = now
                if tokens < 1:
                    await asyncio.sleep((1 - tokens) * interval)
                    tokens = 1.0
                    last = time.monotonic()
                tokens -= 1
            self._write(line)
            if self._writer is not None:
                try:
                    await self._writer.drain()
                except ConnectionError:
                    return

    async def _watchdog(self) -> None:
        """Keeps the link honest: pings the server (a dead link then trips the
        read timeout), wins back the real nickname and rejoins lost channels."""
        ticks = 0
        while True:
            await asyncio.sleep(self.cfg.ping_interval)
            ticks += 1
            self._write(f"PING :chitti-{int(time.time())}")
            if not self._registered:
                if ticks * self.cfg.ping_interval >= 90 and self._writer:
                    log.warning("IRC registration timed out, dropping the connection")
                    self._writer.close()          # the read loop then reconnects
                continue
            self._reclaim_nick()
            if ticks % 2 == 0:
                for ch in self._desired_channels():
                    if ch not in self.joined:
                        self._raw(f"JOIN {ch}")
                self.memory.prune_all()
                cutoff = self.clock() - max(self.cfg.welcome_dedup_seconds, 60)
                for key in [k for k, t in self._welcomed.items() if t < cutoff]:
                    del self._welcomed[key]

    # =============================================================== dispatch
    def _handle_line(self, line: str) -> None:
        prefix, command, params = parse_line(line)
        if command == "PING":
            self._write("PONG :" + (params[-1] if params else ""))
            return
        handler = getattr(self, "_on_" + command, None)
        if handler is not None:
            handler(prefix, params)

    def _on_ERROR(self, prefix, params):
        raise ConnectionError("server sent ERROR: " + " ".join(params))

    def _on_001(self, prefix, params):
        self._registered = True
        self.connected = True
        self.connected_at = self.clock()
        if params:
            self.current_nick = params[0]
        self._rebuild_detector()
        log.info("Connected to IRC as %s", self.current_nick)
        if self.cfg.user_modes:
            self._raw(f"MODE {self.current_nick} {self.cfg.user_modes}")
        self._last_reclaim = self._last_identify = 0.0
        if self._is_me(self.cfg.nick):
            self._identify()
        else:
            self._reclaim_nick()
        self.services_present = None
        self._raw(f"WHOIS {self.cfg.services_nick}")
        for ch in self._desired_channels():
            self._raw(f"JOIN {ch}")

    # ---- keeping the real nickname
    def _identify(self) -> None:
        """Log in to NickServ for the real nickname (needs the password)."""
        if not self.cfg.nickserv_password or not self._is_me(self.cfg.nick):
            return
        if self._password_refused:
            return
        now = time.monotonic()
        if now - self._last_identify < 20:
            return
        self._last_identify = now
        self._raw(f"PRIVMSG {self.cfg.services_nick} :IDENTIFY {self.cfg.nickserv_password}")
        log.info("Identifying to %s as %s", self.cfg.services_nick, self.cfg.nick)

    def _reclaim_nick(self, force: bool = False) -> None:
        """Whatever nickname we ended up with, go back to the real one. With a
        NickServ password, an old copy still holding the name is kicked off first."""
        if not self._registered or self._is_me(self.cfg.nick):
            return
        now = time.monotonic()
        if not force and now - self._last_reclaim < 15:
            return
        self._last_reclaim = now
        want, pw = self.cfg.nick, self.cfg.nickserv_password
        if pw and not force and not self._password_refused:
            # RELEASE frees a name the network is holding; REGAIN removes an old
            # copy and renames us. Commands a network does not know are ignored.
            for word in self.cfg.nick_reclaim_commands:
                self._raw(f"PRIVMSG {self.cfg.services_nick} :{word} {want} {pw}")
        self._raw(f"NICK {want}")
        log.info("Using %s for now, trying to get %s back", self.current_nick, want)

    def _on_NOTICE(self, prefix, params):
        """NickServ asking us to prove who we are -> identify again."""
        if len(params) < 2 or not prefix:
            return
        if irc_lower(prefix.split("!", 1)[0]) != irc_lower(self.cfg.services_nick):
            return
        text = strip_formatting(params[1])
        pw = self.cfg.nickserv_password
        if pw:
            text = text.replace(pw, "****")           # never let the password reach the log
        log.info("%s says: %s", self.cfg.services_nick, text)
        low = text.lower()
        if pw and any(k in low for k in PASSWORD_REFUSED_HINTS):
            if not self._password_refused:
                log.error("%s refused the password. Fix nickserv_password.txt (or "
                          "NICKSERV_PASSWORD) and redeploy; not sending it again until then.",
                          self.cfg.services_nick)
            self._password_refused = True
            return
        if "identify" in low and ("registered" in low or "please" in low):
            self._identify()

    def _nick_taken(self, prefix, params):
        if len(params) > 1 and params[1][:1] in "#&":
            return                                    # 437 about a channel
        if self._registered:
            return                                    # could not win the nick back yet
        self._nick_attempt += 1
        n = self._nick_attempt
        base = self.cfg.nick
        alt = base + "_" * n if n <= 2 else f"{base[:12]}{random.randint(10, 999)}"
        log.warning("Nickname is taken, trying %s", alt)
        if n > 8:
            raise ConnectionError("could not find a free nickname")
        self._write(f"NICK {alt}")

    _on_433 = _on_432 = _on_436 = _on_437 = _nick_taken

    def _on_464(self, prefix, params):
        log.error("The IRC server rejected the server password. Check IRC_SERVER_PASSWORD.")
        self._retry_hint = 120.0

    def _on_465(self, prefix, params):
        log.error("The IRC server says this client is banned: %s", " ".join(params[1:]))
        self._retry_hint = 300.0

    def _join_failed(self, prefix, params):
        log.warning("Could not join %s: %s", params[1] if len(params) > 1 else "?",
                    params[-1] if params else "")

    _on_471 = _on_473 = _on_474 = _on_475 = _on_477 = _join_failed

    def _on_JOIN(self, prefix, params):
        if not params:
            return
        nick = prefix.split("!", 1)[0]
        channel = irc_lower(params[0])
        st = self._state(channel)
        if self._is_me(nick):
            if channel not in self.joined:
                st.users.clear()
            self.joined.add(channel)
            log.info("Joined %s", channel)
            return
        st.users.add(irc_lower(nick))
        self._maybe_welcome(channel, nick)

    def _on_353(self, prefix, params):                 # NAMES reply
        if len(params) >= 4:
            st = self._state(params[2])
            for name in params[3].split():
                st.users.add(irc_lower(name.lstrip("~&@%+!")))

    def _on_PART(self, prefix, params):
        if not params:
            return
        nick = prefix.split("!", 1)[0]
        channel = irc_lower(params[0])
        if self._is_me(nick):
            self.joined.discard(channel)
        else:
            self._state(channel).users.discard(irc_lower(nick))

    def _on_KICK(self, prefix, params):
        if len(params) < 2:
            return
        channel = irc_lower(params[0])
        if self._is_me(params[1]):
            self.joined.discard(channel)
            log.warning("Kicked from %s, rejoining shortly", channel)
            self._spawn(self._rejoin_later(channel))
        else:
            self._state(channel).users.discard(irc_lower(params[1]))

    async def _rejoin_later(self, channel: str) -> None:
        await asyncio.sleep(10)
        if channel not in self.joined:
            self._raw(f"JOIN {channel}")

    def _on_QUIT(self, prefix, params):
        key = irc_lower(prefix.split("!", 1)[0])
        if key == irc_lower(self.cfg.nick):
            self._reclaim_nick(force=True)            # the name just became free
        self._auth_cache.pop(key, None)
        for st in self._states.values():
            st.users.discard(key)

    def _on_NICK(self, prefix, params):
        if not params:
            return
        old, new = prefix.split("!", 1)[0], params[0]
        self._auth_cache.pop(irc_lower(old), None)
        self._auth_cache.pop(irc_lower(new), None)
        if self._is_me(old):
            self.current_nick = new
            self._rebuild_detector()
            log.info("My nickname is now %s", new)
            if self._is_me(self.cfg.nick):
                self._identify()
            else:
                self._last_identify = 0.0
                self._reclaim_nick()                  # renamed by the network: go back
            return
        if irc_lower(old) == irc_lower(self.cfg.nick) and irc_lower(new) != irc_lower(old):
            self._reclaim_nick(force=True)            # the name just became free
        for st in self._states.values():
            if irc_lower(old) in st.users:
                st.users.discard(irc_lower(old))
                st.users.add(irc_lower(new))

    # ---- WHOIS replies (used to verify administrators)
    def _on_311(self, prefix, params):
        if len(params) > 1 and irc_lower(params[1]) == irc_lower(self.cfg.services_nick):
            if self.services_present is None:
                self.services_present = True
                log.info("Network services found: admins must be identified (auto mode)")

    def _on_401(self, prefix, params):
        if len(params) < 2:
            return
        key = irc_lower(params[1])
        if key == irc_lower(self.cfg.services_nick) and self.services_present is None:
            self.services_present = False
            log.info("No %s on this network: admin check falls back to nicknames "
                     "(auto mode)", self.cfg.services_nick)
        waiter = self._whois.pop(key, None)
        if waiter and not waiter["fut"].done():
            waiter["fut"].set_result(False)

    def _on_307(self, prefix, params):                 # "is identified for this nick"
        waiter = self._whois.get(irc_lower(params[1])) if len(params) > 1 else None
        if waiter:
            waiter["identified"] = True

    def _on_330(self, prefix, params):                 # "is logged in as <account>"
        waiter = self._whois.get(irc_lower(params[1])) if len(params) > 2 else None
        if waiter and irc_lower(params[2]) in self._admin_accounts:
            waiter["identified"] = True

    def _on_318(self, prefix, params):                 # end of WHOIS
        waiter = self._whois.pop(irc_lower(params[1]), None) if len(params) > 1 else None
        if waiter and not waiter["fut"].done():
            waiter["fut"].set_result(waiter["identified"])

    def _on_PRIVMSG(self, prefix, params):
        if len(params) < 2:
            return
        target, text = params[0], params[1]
        if target[:1] not in "#&":
            return                                    # never answer private messages
        nick = prefix.split("!", 1)[0]
        self._on_channel_message(irc_lower(target), nick, prefix, text)

    # =============================================================== welcomes
    def _maybe_welcome(self, channel: str, nick: str) -> None:
        if channel not in self._welcome_channels or channel not in self.active:
            return
        key = irc_lower(nick)
        if key in self._ignored or self._is_me(nick):
            return
        now = self.clock()
        self._join_times.append(now)
        last = self._welcomed.get(key)
        if last is not None and now - last < self.cfg.welcome_dedup_seconds:
            return
        # A netsplit healing brings dozens of joins at once: stay quiet then.
        if sum(1 for t in self._join_times if now - t < 10) > 6:
            return
        self._welcomed[key] = now
        self._spawn(self._welcome(channel, nick))

    async def _welcome(self, channel: str, nick: str) -> None:
        await asyncio.sleep(self.cfg.welcome_delay)
        st = self._state(channel)
        if not self.connected or channel not in self.active:
            return
        if irc_lower(nick) not in st.users:           # already left again
            return
        text = random.choice(WELCOME_MESSAGES).format(username=nick)
        self.say(channel, text)
        self.memory.add(channel, self.current_nick, text, is_bot=True)
        now = self.clock()
        st.last_bot_ts = now
        st.followup_until = now + self.cfg.followup_window   # they may answer "how are you?"
        st.followup_skips = 0

    # ======================================================= channel messages
    def _on_channel_message(self, channel: str, nick: str, prefix: str, text: str) -> None:
        if self._is_me(nick):
            return
        key = irc_lower(nick)
        now = self.clock()
        st = self._state(channel)

        if text.startswith("\x01"):
            body = text.strip("\x01")
            if not body.upper().startswith("ACTION "):
                return                                # other CTCP: ignore
            text = f"* {nick} {body[7:]}"
        text = strip_formatting(text)
        if not text:
            return

        if key in self._ignored:
            # Ignored completely - except that a game bot talking tells us a
            # game is running, which makes Chitti keep quiet.
            if key in self._game_bots:
                st.game_until = now + self.cfg.game_quiet_seconds
            return

        if text.startswith("!"):
            cmd = text.split(None, 1)[0].lower()
            if cmd in ADMIN_COMMANDS or cmd in PUBLIC_COMMANDS:
                self._spawn(self._handle_command(channel, nick, prefix, text))
                return
        if text[:1] in "!.@" and looks_like_game(text):
            st.game_until = now + self.cfg.game_quiet_seconds
            return
        if text[:1] == "!":
            return                                    # some other bot's command

        if channel not in self.active:
            return

        prev = st.last_by_user.get(key)
        norm = normalize(text)
        st.last_by_user[key] = (norm, now)
        if len(st.last_by_user) > 500:
            st.last_by_user.clear()
        if prev and prev[0] == norm and now - prev[1] < self.cfg.duplicate_window:
            return                                    # repeated message

        self.memory.add(channel, nick, text)
        st.seq += 1
        st.last_human_ts = now
        st.recent_ts.append(now)

        if looks_like_game(text):
            st.game_until = now + self.cfg.game_quiet_seconds

        cand = self._classify(st, nick, text, now)
        if cand is None:
            return
        cand.seq = st.seq
        if st.pending is None or PRIORITY[cand.reason] >= PRIORITY[st.pending.reason]:
            st.pending = cand
        if st.worker is None or st.worker.done():
            st.worker = self._spawn(self._channel_worker(channel, st))

    def _classify(self, st: ChannelState, nick: str, text: str, now: float) -> Optional[Candidate]:
        kind, direct = self.detector.detect(text)
        if kind == "strong":
            return Candidate("strong", nick, text, now, True)
        if now < st.game_until:
            return None                               # never interrupt a game
        if kind == "soft":
            return Candidate("soft", nick, text, now, direct)
        m = re.match(r"^\s*@?([^\s:,@]+)[:,]\s", text)
        addressed_other = bool(m and irc_lower(m.group(1)) in st.users)
        if now < st.followup_until and not addressed_other:
            return Candidate("followup", nick, text, now)
        if self.abuse.hint(text):
            return Candidate("abuse", nick, text, now)
        if addressed_other:
            return None
        if looks_like_question(text):
            return Candidate("question", nick, text, now)
        words = len(text.split())
        if self.cfg.moderation_check_all or (
                words >= 6 and random.random() < self.cfg.chime_probability):
            return Candidate("chime", nick, text, now)
        return None

    def _is_busy(self, st: ChannelState, now: float) -> bool:
        recent = sum(1 for t in st.recent_ts if now - t < self.cfg.busy_window)
        return recent >= self.cfg.busy_message_count

    def _cooldown_ok(self, st: ChannelState, cand: Candidate, now: float) -> bool:
        cfg = self.cfg
        log_ = st.replied_to.get(irc_lower(cand.nick))
        last_user = log_[-1] if log_ else 0.0
        # Loop guard: never more than 6 replies a minute to the same nick
        # (protects against two bots talking to each other forever).
        if log_ and sum(1 for t in log_ if now - t < 60) >= 6:
            return False
        if cand.reason in ("strong", "soft"):
            return now - last_user >= cfg.mention_cooldown
        if cand.reason == "abuse":
            return now - st.last_warn_ts >= cfg.moderation_cooldown
        if now - last_user < cfg.user_cooldown:
            return False
        if cand.reason == "followup":
            return now - st.last_bot_ts >= cfg.followup_gap
        return now - st.last_bot_ts >= cfg.auto_cooldown

    async def _channel_worker(self, channel: str, st: ChannelState) -> None:
        """One worker per channel: picks the best pending trigger, waits for a
        natural pause, and makes at most one AI request at a time."""
        try:
            while st.pending is not None:
                cand = st.pending
                now = self.clock()
                if cand.reason not in ("strong", "soft"):
                    if now - cand.ts > self.cfg.candidate_max_age:
                        if st.pending is cand:
                            st.pending = None
                        continue
                    if now - st.last_human_ts < self.cfg.lull_seconds or self._is_busy(st, now):
                        await asyncio.sleep(min(0.25, max(0.02, self.cfg.lull_seconds / 4)))
                        continue
                st.pending = None
                if channel not in self.active or not self._cooldown_ok(st, cand, now):
                    continue
                await self._respond(channel, st, cand)
        finally:
            if st.worker is asyncio.current_task():
                st.worker = None

    async def _respond(self, channel: str, st: ChannelState, cand: Candidate) -> None:
        cfg = self.cfg
        now = self.clock()
        history = self.memory.recent(channel, cfg.context_messages, cfg.context_chars)
        system, user = build_prompts(
            nick=self.current_nick, channel=channel,
            persona=self.persona or DEFAULT_PERSONALITY, history=history,
            reason=cand.reason, trigger_nick=cand.nick, trigger_text=cand.text,
            max_chars=cfg.max_response_chars, in_game=now < st.game_until,
            warned_recently=now - st.last_warn_ts < cfg.moderation_cooldown, now=now,
            creator=cfg.creator_name)
        try:
            async with self._ai_sem:
                raw = await self.ai.complete(system, user)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not isinstance(exc, AIError):
                log.exception("Unexpected AI failure")
            # Technical details stay in the log. The channel only ever sees the
            # friendly line, and only when someone was actually talking to Chitti.
            if cand.reason == "strong" or (cand.reason == "soft" and cand.direct):
                now = self.clock()
                if now - st.last_fallback_ts >= cfg.fallback_cooldown and self.connected:
                    st.last_fallback_ts = now
                    self.say(channel, AI_FALLBACK_MESSAGE)
                    st.replied_to.setdefault(irc_lower(cand.nick), deque(maxlen=10)).append(now)
            return

        kind, text = parse_reply(raw, cand.reason)
        now = self.clock()
        if kind == "skip":
            if cand.reason == "followup":
                st.followup_skips += 1
                if st.followup_skips >= 2:            # the chat has moved on
                    st.followup_until = 0.0
            return
        if kind == "warn" and now - st.last_warn_ts < cfg.moderation_cooldown:
            return
        if not self.connected or channel not in self.active:
            return
        # Unprompted remarks are dropped if the chat moved on while thinking.
        if cand.reason in ("question", "chime") and st.seq - cand.seq >= 3:
            return
        lines = sanitize_reply(text, bot_names=[cfg.nick, self.current_nick],
                               max_chars=cfg.max_response_chars,
                               max_lines=cfg.max_response_lines)
        if not lines:
            return
        norm = normalize(" ".join(lines))
        if norm in st.bot_texts and cand.reason != "strong":
            return                                    # don't repeat ourselves
        if cfg.typing_delay:
            await asyncio.sleep(min(0.5 + 0.012 * len(norm), 2.5))
            if not self.connected or channel not in self.active:
                return
        for line in lines:
            self.say(channel, line)
            self.memory.add(channel, self.current_nick, line, is_bot=True)
        now = self.clock()
        st.bot_texts.append(norm)
        st.last_bot_ts = now
        st.replied_to.setdefault(irc_lower(cand.nick), deque(maxlen=10)).append(now)
        if len(st.replied_to) > 500:
            st.replied_to.clear()
        if kind == "warn":
            st.last_warn_ts = now
        else:
            st.followup_until = now + cfg.followup_window
            st.followup_skips = 0

    # =============================================================== commands
    async def _verify_admin(self, nick: str, prefix: str) -> Tuple[bool, str]:
        mode = self.cfg.admin_auth_mode
        if mode == "auto":
            mode = "nick" if self.services_present is False else "registered"
        if mode in ("hostmask", "both"):
            masks = [irc_lower(m) for m in self.cfg.admin_hostmasks]
            if not any(fnmatch.fnmatchcase(irc_lower(prefix), m) for m in masks):
                return False, "your host isn't on my admin list"
        if mode in ("registered", "both"):
            if not await self._whois_identified(nick, prefix):
                return False, f"please identify with {self.cfg.services_nick} first"
        return True, ""

    async def _whois_identified(self, nick: str, prefix: str) -> bool:
        key = irc_lower(nick)
        now = self.clock()
        cached = self._auth_cache.get(key)
        if cached and cached[0] == prefix and now - cached[1] < 300:
            return True
        waiter = self._whois.get(key)
        if waiter is None:
            waiter = {"fut": asyncio.get_running_loop().create_future(), "identified": False}
            self._whois[key] = waiter
            self._raw(f"WHOIS {nick}")
        try:
            ok = await asyncio.wait_for(asyncio.shield(waiter["fut"]), timeout=10)
        except asyncio.TimeoutError:
            self._whois.pop(key, None)
            ok = False
        if ok:
            self._auth_cache[key] = (prefix, now)
        return ok

    async def _handle_command(self, channel: str, nick: str, prefix: str, text: str) -> None:
        parts = text.strip().split(None, 1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""
        key = irc_lower(nick)
        now = self.clock()
        is_admin_nick = key in self._admins

        if cmd == "!help":
            if channel not in self.active and not is_admin_nick:
                return
            if now - self._denied.get("help:" + channel, 0) < 5:
                return
            self._denied["help:" + channel] = now
            self.say(channel, f"Hi! I'm {self.current_nick}, the channel's AI. Just say my "
                              "name to chat with me. Commands: !help")
            if is_admin_nick:
                self.say(channel, "Admins: !activate #channel | !deactivate #channel | "
                                  "!channels | !actas <personality> | !actas clr | !status")
            return

        if not is_admin_nick:
            if channel in self.active and now - self._denied.get(key, 0) > 30:
                self._denied[key] = now
                if len(self._denied) > 500:
                    self._denied.clear()
                self.say(channel, f"Sorry {nick}, that one is for admins only.")
            return
        ok, why = await self._verify_admin(nick, prefix)
        if not ok:
            log.warning("Admin command from %s (%s) refused: %s", nick, prefix, why)
            self.say(channel, f"{nick}: I can't confirm it's really you — {why}.")
            return
        log.info("Admin command from %s in %s: %s", nick, channel, cmd)

        try:
            if cmd == "!activate":
                await self._cmd_activate(channel, arg, True)
            elif cmd == "!deactivate":
                await self._cmd_activate(channel, arg, False)
            elif cmd == "!channels":
                quiet = sorted(c for c in self.joined if c not in self.active)
                self.say(channel, "Active: " + (", ".join(sorted(self.active)) or "none")
                         + " | Joined but quiet: " + (", ".join(quiet) or "none"))
            elif cmd == "!actas":
                await self._cmd_actas(channel, arg)
            elif cmd == "!status":
                self._cmd_status(channel)
        except Exception:
            log.exception("Command %s failed", cmd)
            self.say(channel, "Hmm, I couldn't save that. Please try again in a moment.")

    async def _cmd_activate(self, channel: str, arg: str, on: bool) -> None:
        target = irc_lower(arg.split()[0]) if arg else channel
        if not CHANNEL_RE.match(target):
            self.say(channel, "Usage: !activate #channel  /  !deactivate #channel")
            return
        await asyncio.to_thread(self.storage.set_channel_active, target, on)
        if on:
            self.active.add(target)
            if target not in self.joined:
                self._raw(f"JOIN {target}")
            self.say(channel, f"Done! I'm now chatting in {target}. 😊")
        else:
            self.active.discard(target)
            self.memory.clear(target)
            self._state(target).pending = None
            self.say(channel, f"Okay, I'll stay quiet in {target}.")

    async def _cmd_actas(self, channel: str, arg: str) -> None:
        clean = strip_formatting(arg).strip("*").strip()
        if not clean:
            current = self.persona or "default"
            self.say(channel, "Current personality: " + current[:300])
            return
        if clean.lower() in ("clr", "clear", "reset", "default"):
            await asyncio.to_thread(self.storage.clear_personality)
            self.persona = None
            self.say(channel, "Back to my usual self. 😊")
            return
        clean = clean[:MAX_PERSONA_CHARS]
        await asyncio.to_thread(self.storage.set_personality, clean)
        self.persona = clean
        self.say(channel, "Got it, new personality loaded. 😎")

    def _cmd_status(self, channel: str) -> None:
        now = self.clock()
        ai = self.ai.status()
        if not ai["configured"]:
            ai_text = "no API key set"
        elif ai["last_error_at"] and (not ai["last_ok"] or ai["last_error_at"] > ai["last_ok"]):
            ai_text = f"having trouble ({ai['last_error']})"
        elif ai["last_ok"]:
            ai_text = f"ok, last answer {human_duration(now - ai['last_ok'])} ago"
        else:
            ai_text = "ready"
        up = human_duration(now - (self.connected_at or now))
        self.say(channel,
                 f"Connected as {self.current_nick} to {self.cfg.irc_host} for {up} | "
                 f"running {human_duration(now - self.started_at)} | "
                 f"active: {', '.join(sorted(self.active)) or 'none'} | "
                 f"AI ({ai['model']}): {ai_text} | "
                 f"personality: {'custom' if self.persona else 'default'} | "
                 f"remembering {sum(self.memory.count(c) for c in self.active)} recent messages")
