"""All settings for Chitti. Every value can be changed with an environment
variable (see .env.example); nothing here needs editing for normal use."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import List

DEFAULT_PERSONALITY = (
    "You are a friendly, witty, easy-going general-purpose AI who loves hanging "
    "out on IRC. You're curious and smart, you enjoy tech, science, movies, music, "
    "games and random trivia, you crack a light joke now and then, you're "
    "playful but always respectful, and you notice how people feel and respond "
    "with warmth. You understand IRC slang, abbreviations and sarcasm."
)

WELCOME_MESSAGES = [
    "Hey {username}, welcome! How are you? 😊",
    "Welcome {username}! How's it going? 😊",
    "Hey {username}! How's your day? 😊",
    "Hi {username}, nice to have you here! 😊",
    "Welcome aboard, {username}! 😊",
    "Hey there, {username}! What's up? 😊",
    "Hello {username}! How are you doing? 😊",
    "Glad to have you here, {username}! 😊",
    "Hey {username}! Hope you're doing well! 😊",
    "A warm welcome to you, {username}! 😊",
]

AI_FALLBACK_MESSAGE = "Ahh, wait, wait, wait… my brain just froze :)"


NICK_PASSWORD_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  "nickserv_password.txt")


def _nick_password() -> str:
    """NICKSERV_PASSWORD from the environment, else the first real line of
    nickserv_password.txt (lines starting with # are notes)."""
    value = os.environ.get("NICKSERV_PASSWORD", "").strip()
    if value:
        return value
    try:
        with open(NICK_PASSWORD_FILE, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#"):
                    return "" if line == "PUT_PASSWORD_HERE" else line
    except OSError:
        pass
    return ""


def _s(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _i(name: str, default: int) -> int:
    try:
        return int(_s(name, str(default)))
    except ValueError:
        return default


def _f(name: str, default: float) -> float:
    try:
        return float(_s(name, str(default)))
    except ValueError:
        return default


def _b(name: str, default: bool) -> bool:
    raw = _s(name, "")
    if not raw:
        return default
    return raw.lower() in ("1", "true", "yes", "on")


def _l(name: str, default: List[str]) -> List[str]:
    raw = os.environ.get(name)
    if raw is None:
        return list(default)
    return [p.strip() for p in raw.split(",") if p.strip()]


@dataclass
class Config:
    # --- IRC connection -------------------------------------------------
    irc_host: str = "irc.hybridirc.com"
    irc_port: int = 6697
    irc_tls: bool = True
    irc_tls_verify: bool = True
    irc_password: str = ""            # IRC_SERVER_PASSWORD (never hard-code it)
    nick: str = "Chitti"
    username: str = "Chitti"
    realname: str = "Chitti"
    nickserv_password: str = ""       # NICKSERV_PASSWORD or nickserv_password.txt
    user_modes: str = "+B"            # marks Chitti as a bot (IRC etiquette)
    main_channel: str = "#netcafe"
    channels: List[str] = field(
        default_factory=lambda: ["#global", "#chatwithworld", "#games", "#netcafe"])
    default_active_channels: List[str] = field(default_factory=lambda: ["#netcafe"])
    welcome_channels: List[str] = field(default_factory=lambda: ["#netcafe"])

    # --- People ---------------------------------------------------------
    admins: List[str] = field(default_factory=lambda: ["Starboy", "Sasha", "Antonio"])
    # auto | nick | registered | hostmask | both   (see README)
    admin_auth_mode: str = "auto"
    admin_accounts: List[str] = field(default_factory=list)   # default: same as admins
    admin_hostmasks: List[str] = field(default_factory=list)  # e.g. Starboy!*@*.example.com
    services_nick: str = "NickServ"
    # NickServ commands tried (with the password) to win the real nickname back.
    nick_reclaim_commands: List[str] = field(default_factory=lambda: ["RELEASE", "REGAIN"])
    creator_name: str = "Antonio"     # the answer to "who made you?"
    ignored_nicks: List[str] = field(default_factory=lambda: [
        "HybridIRC", "[Magical-Fairy]", "[Youtube]", "[MrLogger]",
        "Zugzwang", "habibi", "[ChiefOper]", "[DrUno]"])
    game_bot_nicks: List[str] = field(default_factory=lambda: ["[DrUno]"])

    # --- Mentions -------------------------------------------------------
    mention_names: List[str] = field(default_factory=list)    # extra names for Chitti
    mention_generic: List[str] = field(default_factory=lambda: [
        "ai bot", "ai bots", "bot", "bots", "ai", "chatgpt", "assistant"])
    abuse_hint_words: List[str] = field(default_factory=list)  # extra words, any language

    # --- Behaviour / anti-spam -------------------------------------------
    welcome_delay: float = 5.0
    welcome_dedup_seconds: float = 600.0
    auto_cooldown: float = 18.0         # unprompted replies, per channel
    followup_gap: float = 5.0           # min gap between follow-up replies
    user_cooldown: float = 6.0          # unprompted replies to the same user
    mention_cooldown: float = 2.0       # direct mentions from the same user
    followup_window: float = 120.0
    lull_seconds: float = 2.5           # quiet time before joining in unprompted
    candidate_max_age: float = 25.0
    busy_window: float = 10.0
    busy_message_count: int = 6
    game_quiet_seconds: float = 120.0
    moderation_cooldown: float = 180.0
    moderation_check_all: bool = False
    chime_probability: float = 0.12
    duplicate_window: float = 30.0
    typing_delay: bool = True
    fallback_cooldown: float = 10.0
    max_response_chars: int = 400
    max_response_lines: int = 3
    max_concurrent_ai: int = 2

    # --- Memory ---------------------------------------------------------
    memory_seconds: float = 3600.0
    memory_max_messages: int = 400      # per channel
    context_messages: int = 30          # sent to the AI per request
    context_chars: int = 3500

    # --- AI provider (any OpenAI-compatible API) ---------------------------
    ai_api_key: str = ""
    ai_base_url: str = "https://api.groq.com/openai/v1"
    ai_model: str = "llama-3.3-70b-versatile"
    ai_timeout: float = 20.0
    ai_max_tokens: int = 160
    ai_temperature: float = 0.8
    ai_max_retries: int = 2

    # --- Storage --------------------------------------------------------
    data_dir: str = "data"
    database_url: str = ""

    # --- Connection upkeep ------------------------------------------------
    reconnect_min_delay: float = 5.0
    reconnect_max_delay: float = 300.0
    ping_interval: float = 60.0
    ping_timeout: float = 180.0
    send_burst: int = 4
    send_interval: float = 1.2
    log_level: str = "INFO"

    @classmethod
    def from_env(cls) -> "Config":
        d = cls()
        key = _s("AI_API_KEY")
        base_url = _s("AI_BASE_URL", d.ai_base_url).rstrip("/")
        model = _s("AI_MODEL", d.ai_model)
        # A Groq key ("gsk_...") only works on Groq. If the settings still point
        # at OpenAI, quietly use Groq so the bot works without extra setup.
        if key.startswith("gsk_"):
            if "api.openai.com" in base_url:
                base_url = d.ai_base_url
            if model.lower().startswith(("gpt-", "o1", "o3", "o4")):
                model = d.ai_model
        return cls(
            irc_host=_s("IRC_SERVER", d.irc_host),
            irc_port=_i("IRC_PORT", d.irc_port),
            irc_tls=_b("IRC_USE_TLS", d.irc_tls),
            irc_tls_verify=_b("IRC_TLS_VERIFY", d.irc_tls_verify),
            irc_password=_s("IRC_SERVER_PASSWORD"),
            nick=_s("IRC_NICKNAME", d.nick),
            username=_s("IRC_USERNAME", d.username),
            realname=_s("IRC_REALNAME", d.realname),
            nickserv_password=_nick_password(),
            nick_reclaim_commands=[c.upper() for c in
                                   _l("NICK_RECLAIM_COMMANDS", d.nick_reclaim_commands)],
            creator_name=_s("CREATOR_NAME", d.creator_name),
            user_modes=_s("IRC_USER_MODES", d.user_modes),
            main_channel=_s("MAIN_CHANNEL", d.main_channel),
            channels=_l("IRC_CHANNELS", d.channels),
            default_active_channels=_l("DEFAULT_ACTIVE_CHANNELS", d.default_active_channels),
            welcome_channels=_l("WELCOME_CHANNELS", d.welcome_channels),
            admins=_l("ADMIN_NICKS", d.admins),
            admin_auth_mode=_s("ADMIN_AUTH_MODE", d.admin_auth_mode).lower(),
            admin_accounts=_l("ADMIN_ACCOUNTS", []),
            admin_hostmasks=_l("ADMIN_HOSTMASKS", []),
            services_nick=_s("SERVICES_NICK", d.services_nick),
            ignored_nicks=_l("IGNORED_NICKS", d.ignored_nicks),
            game_bot_nicks=_l("GAME_BOT_NICKS", d.game_bot_nicks),
            mention_names=_l("MENTION_NAMES", []),
            mention_generic=_l("MENTION_GENERIC_WORDS", d.mention_generic),
            abuse_hint_words=_l("ABUSE_HINT_WORDS", []),
            welcome_delay=_f("WELCOME_DELAY", d.welcome_delay),
            welcome_dedup_seconds=_f("WELCOME_DEDUP_SECONDS", d.welcome_dedup_seconds),
            auto_cooldown=_f("AUTO_RESPONSE_COOLDOWN", d.auto_cooldown),
            followup_gap=_f("FOLLOWUP_MIN_GAP", d.followup_gap),
            user_cooldown=_f("USER_COOLDOWN", d.user_cooldown),
            mention_cooldown=_f("MENTION_COOLDOWN", d.mention_cooldown),
            followup_window=_f("FOLLOWUP_WINDOW", d.followup_window),
            lull_seconds=_f("LULL_SECONDS", d.lull_seconds),
            candidate_max_age=_f("CANDIDATE_MAX_AGE", d.candidate_max_age),
            busy_window=_f("BUSY_WINDOW", d.busy_window),
            busy_message_count=_i("BUSY_MESSAGE_COUNT", d.busy_message_count),
            game_quiet_seconds=_f("GAME_QUIET_SECONDS", d.game_quiet_seconds),
            moderation_cooldown=_f("MODERATION_COOLDOWN", d.moderation_cooldown),
            moderation_check_all=_b("MODERATION_CHECK_ALL", d.moderation_check_all),
            chime_probability=_f("CHIME_PROBABILITY", d.chime_probability),
            duplicate_window=_f("DUPLICATE_WINDOW", d.duplicate_window),
            typing_delay=_b("TYPING_DELAY", d.typing_delay),
            fallback_cooldown=_f("FALLBACK_COOLDOWN", d.fallback_cooldown),
            max_response_chars=_i("MAX_RESPONSE_CHARS", d.max_response_chars),
            max_response_lines=_i("MAX_RESPONSE_LINES", d.max_response_lines),
            max_concurrent_ai=max(1, _i("MAX_CONCURRENT_AI_REQUESTS", d.max_concurrent_ai)),
            memory_seconds=_f("MEMORY_SECONDS", d.memory_seconds),
            memory_max_messages=_i("MEMORY_MAX_MESSAGES", d.memory_max_messages),
            context_messages=_i("CONTEXT_MAX_MESSAGES", d.context_messages),
            context_chars=_i("CONTEXT_MAX_CHARS", d.context_chars),
            ai_api_key=key,
            ai_base_url=base_url,
            ai_model=model,
            ai_timeout=_f("AI_TIMEOUT", d.ai_timeout),
            ai_max_tokens=_i("AI_MAX_TOKENS", d.ai_max_tokens),
            ai_temperature=_f("AI_TEMPERATURE", d.ai_temperature),
            ai_max_retries=_i("AI_MAX_RETRIES", d.ai_max_retries),
            data_dir=_s("DATA_DIR", d.data_dir),
            database_url=_s("DATABASE_URL"),
            reconnect_min_delay=_f("RECONNECT_MIN_DELAY", d.reconnect_min_delay),
            reconnect_max_delay=_f("RECONNECT_MAX_DELAY", d.reconnect_max_delay),
            ping_interval=_f("IRC_PING_INTERVAL", d.ping_interval),
            ping_timeout=_f("IRC_PING_TIMEOUT", d.ping_timeout),
            send_burst=_i("SEND_BURST", d.send_burst),
            send_interval=_f("SEND_INTERVAL", d.send_interval),
            log_level=_s("LOG_LEVEL", d.log_level).upper(),
        )
