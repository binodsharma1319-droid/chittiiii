"""A pretend IRC server and a pretend AI, so the whole bot can be exercised
end to end without touching the real network."""
import asyncio
import time

from ai import AIError
from bot import ChittiBot
from config import Config
from storage import Storage


class FakeIRCServer:
    def __init__(self, taken_nicks=(), identified=(), services=True, nick_password=None):
        self.nick_password = nick_password
        self.taken = {n.lower() for n in taken_nicks}
        self.identified = {n.lower() for n in identified}
        self.services = services
        self.received = []          # every line the bot sent, across connections
        self.connections = 0
        self.nick = None
        self.writer = None
        self.server = None
        self.port = None

    async def start(self):
        self.server = await asyncio.start_server(self._client, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]

    async def stop(self):
        self.drop()
        self.server.close()

    def drop(self):
        if self.writer:
            self.writer.close()
            self.writer = None

    def send(self, line):
        self.writer.write((line + "\r\n").encode("utf-8"))

    def msg(self, nick, channel, text):
        self.send(f":{nick}!u@host.example PRIVMSG {channel} :{text}")

    def join(self, nick, channel):
        self.send(f":{nick}!u@host.example JOIN {channel}")

    async def _client(self, reader, writer):
        self.connections += 1
        self.writer = writer
        nick = None
        try:
            while True:
                raw = await reader.readline()
                if not raw:
                    return
                line = raw.decode("utf-8").rstrip("\r\n")
                self.received.append(line)
                cmd, _, rest = line.partition(" ")
                cmd = cmd.upper()
                if cmd == "NICK":
                    if rest.lower() in self.taken:
                        self.send(f":srv 433 * {rest} :Nickname is already in use")
                    else:
                        if getattr(writer, "_welcomed", False) and nick != rest:
                            self.send(f":{nick}!u@h NICK {rest}")
                        nick = self.nick = rest
                elif cmd == "PRIVMSG" and rest.lower().startswith("nickserv :"):
                    words = rest.split(" :", 1)[1].split()
                    if words and words[0] in ("RELEASE", "REGAIN", "IDENTIFY") \
                            and self.nick_password and words[-1] != self.nick_password:
                        self.send(f":NickServ!s@services NOTICE {nick} :Invalid password "
                                  f"for \x02Chitti\x02.")
                    elif (len(words) == 3 and words[0] in ("RELEASE", "REGAIN")
                            and self.nick_password and words[2] == self.nick_password):
                        self.taken.discard(words[1].lower())
                elif cmd == "USER" or (cmd == "NICK" and nick and "USER" in
                                       " ".join(self.received[-4:])):
                    pass
                if nick and any(l.startswith("USER ") for l in self.received) \
                        and not getattr(writer, "_welcomed", False):
                    writer._welcomed = True
                    self.send(f":srv 001 {nick} :Welcome")
                if cmd == "PING":
                    self.send(f":srv PONG srv {rest}")
                elif cmd == "JOIN":
                    self.send(f":{nick}!u@h JOIN {rest}")
                    self.send(f":srv 353 {nick} = {rest} :{nick} @Starboy Bob Alice")
                    self.send(f":srv 366 {nick} {rest} :End of NAMES")
                elif cmd == "WHOIS":
                    who = rest.strip()
                    if who.lower() == "nickserv" and not self.services:
                        self.send(f":srv 401 {nick} {who} :No such nick")
                        continue
                    self.send(f":srv 311 {nick} {who} u host * :real")
                    if who.lower() in self.identified:
                        self.send(f":srv 307 {nick} {who} :is identified for this nick")
                    self.send(f":srv 318 {nick} {who} :End of WHOIS")
        except (ConnectionError, asyncio.CancelledError):
            pass

    def privmsgs(self, channel=None):
        out = []
        for l in self.received:
            if l.startswith("PRIVMSG "):
                target, _, text = l[8:].partition(" :")
                if channel is None or target.lower() == channel.lower():
                    out.append(text)
        return out

    async def wait_for(self, predicate, timeout=3.0):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if predicate():
                return True
            await asyncio.sleep(0.01)
        return predicate()


class FakeAI:
    """Answers with queued replies; 'SKIP' when the queue is empty."""

    def __init__(self):
        self.replies = []
        self.calls = []             # (system, user)
        self.fail = None
        self.last_ok = None

    async def complete(self, system, user):
        self.calls.append((system, user))
        if self.fail:
            raise AIError(self.fail)
        return self.replies.pop(0) if self.replies else "SKIP"

    def status(self):
        return {"configured": True, "model": "fake", "last_ok": None,
                "last_error": None, "last_error_at": None}

    async def aclose(self):
        pass


def make_config(port, **over):
    base = dict(
        irc_host="127.0.0.1", irc_port=port, irc_tls=False, irc_password="pw-for-tests",
        welcome_delay=0.15, lull_seconds=0.05, typing_delay=False, send_interval=0,
        auto_cooldown=0, followup_gap=0, user_cooldown=0, mention_cooldown=0,
        chime_probability=0.0, reconnect_min_delay=0.05, reconnect_max_delay=0.2,
        fallback_cooldown=0, ai_api_key="test-key", duplicate_window=0)
    base.update(over)
    return Config(**base)


class Rig:
    """Bot + fake server + fake AI, started and stopped around each test."""

    def __init__(self, tmp_path, server=None, **cfg):
        self.server = server or FakeIRCServer(identified=["starboy", "sasha", "antonio"])
        self.ai = FakeAI()
        self.tmp_path = tmp_path
        self.cfg_over = cfg

    async def __aenter__(self):
        await self.server.start()
        self.cfg = make_config(self.server.port, data_dir=str(self.tmp_path), **self.cfg_over)
        self.storage = Storage(self.cfg.data_dir, "", self.cfg.default_active_channels)
        self.bot = ChittiBot(self.cfg, self.storage, ai=self.ai)
        self.task = asyncio.create_task(self.bot.run_forever())
        assert await self.server.wait_for(lambda: len(self.bot.joined) >= 4), "bot did not join"
        return self

    async def __aexit__(self, *exc):
        self.bot.stop()
        await asyncio.sleep(0.05)
        self.task.cancel()
        try:
            await self.task
        except BaseException:
            pass
        await self.server.stop()
        self.storage.close()

    async def settle(self, seconds=0.3):
        await asyncio.sleep(seconds)
