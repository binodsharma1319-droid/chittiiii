"""End-to-end checks: the real bot talking to a pretend IRC server and AI."""
import asyncio

from config import AI_FALLBACK_MESSAGE, WELCOME_MESSAGES
from storage import Storage
from tests.helpers import FakeIRCServer, Rig

IGNORED = ["HybridIRC", "[Magical-Fairy]", "[Youtube]", "[MrLogger]", "Zugzwang", "habibi",
           "[ChiefOper]", "[DrUno]"]


def run(coro):
    asyncio.run(coro)


def test_connects_with_password_and_joins_all_channels(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            got = r.server.received
            assert got[0] == "PASS pw-for-tests"
            assert "NICK Chitti" in got and "USER Chitti 0 * :Chitti" in got
            joins = {l.split()[1] for l in got if l.startswith("JOIN ")}
            assert joins == {"#global", "#chatwithworld", "#games", "#netcafe"}
            assert r.bot.health()["bot_connected"] is True
            assert r.bot.active == {"#netcafe"}
    run(go())


def test_only_answers_in_netcafe_by_default(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            r.ai.replies = ["SAY: Tokyo!"]
            r.server.msg("Bob", "#global", "Chitti, what is the capital of Japan?")
            r.server.msg("Bob", "#games", "hey bot")
            await r.settle()
            assert r.ai.calls == [] and r.server.privmsgs() == []
            r.server.msg("Bob", "#netcafe", "Chitti, what is the capital of Japan?")
            assert await r.server.wait_for(lambda: r.server.privmsgs("#netcafe") == ["Tokyo!"])
    run(go())


def test_never_answers_private_messages(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            r.server.send(":Bob!u@h PRIVMSG Chitti :Chitti hello?")
            r.server.send(":Starboy!u@h PRIVMSG Chitti :!activate #global")
            await r.settle()
            assert r.ai.calls == [] and r.server.privmsgs() == []
            assert r.bot.active == {"#netcafe"}
    run(go())


def test_follow_up_without_mention(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            r.ai.replies = ["SAY: Tokyo!", "SAY: Not personally, but it looks amazing!",
                            "SAY: The nightlife there is wild."]
            r.server.msg("User1", "#netcafe", "Chitti, what is the capital of Japan?")
            assert await r.server.wait_for(lambda: len(r.server.privmsgs()) == 1)
            r.server.msg("User2", "#netcafe", "Have you ever been there?")
            assert await r.server.wait_for(lambda: len(r.server.privmsgs()) == 2)
            r.server.msg("User3", "#netcafe", "What about its nightlife?")
            assert await r.server.wait_for(lambda: len(r.server.privmsgs()) == 3)
            # The AI saw the whole conversation, including Chitti's own answers.
            last_prompt = r.ai.calls[-1][1]
            assert "<User1> Chitti, what is the capital of Japan?" in last_prompt
            assert "<Chitti> Tokyo!" in last_prompt
            assert "<User2> Have you ever been there?" in last_prompt
            assert "may continue the conversation" in last_prompt
    run(go())


def test_follow_up_window_closes_when_chat_moves_on(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            r.ai.replies = ["SAY: Tokyo!"]            # afterwards the fake AI says SKIP
            r.server.msg("User1", "#netcafe", "Chitti capital of Japan?")
            assert await r.server.wait_for(lambda: len(r.ai.calls) == 1)
            r.server.msg("Bob", "#netcafe", "anyway lunch was great today")
            assert await r.server.wait_for(lambda: len(r.ai.calls) == 2)
            r.server.msg("Alice", "#netcafe", "nice, mine too")
            assert await r.server.wait_for(lambda: len(r.ai.calls) == 3)
            r.server.msg("Bob", "#netcafe", "ok see you")
            r.server.msg("Bob", "#netcafe", "Alice: tomorrow then")
            await r.settle()
            assert len(r.ai.calls) == 3               # stopped checking
            assert r.server.privmsgs() == ["Tokyo!"]
    run(go())


def test_stays_out_of_ordinary_chat_and_messages_to_others(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            for nick, text in [("Bob", "hi Alice"), ("Alice", "hey Bob!"), ("Bob", "lol"),
                               ("Alice", "Bob: did you see the match yesterday?"),
                               ("Bob", "brb"), ("Alice", "!seen Carol")]:
                r.server.msg(nick, "#netcafe", text)
            await r.settle()
            assert r.ai.calls == [] and r.server.privmsgs() == []
    run(go())


def test_waits_for_a_pause_in_rapid_chat(tmp_path):
    async def go():
        async with Rig(tmp_path, lull_seconds=0.3, busy_window=0.6) as r:
            r.ai.replies = ["SAY: about 384,400 km"]
            r.server.msg("Bob", "#netcafe", "how far away is the moon?")
            for i in range(7):                        # rapid back-and-forth
                await asyncio.sleep(0.05)
                r.server.msg("Alice" if i % 2 else "Bob", "#netcafe", f"haha {i}")
            assert r.ai.calls == []                   # did not interrupt
            assert await r.server.wait_for(lambda: len(r.ai.calls) == 1, timeout=3)
    run(go())


def test_does_not_interrupt_uno(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            r.server.msg("[DrUno]", "#netcafe", "Bob plays Red 5. Alice's turn!")
            r.server.msg("Alice", "#netcafe", "who has the wild card?")
            r.server.msg("Alice", "#netcafe", "this bot is cheating lol")
            r.server.msg("Bob", "#netcafe", "!uno")
            r.server.msg("Bob", "#netcafe", "r5")
            r.server.msg("Bob", "#netcafe", "what colour should I pick now?")
            await r.settle()
            assert r.ai.calls == [] and r.server.privmsgs() == []
            # Being called by name still works during a game.
            r.ai.replies = ["SAY: I'm just watching 😄"]
            r.server.msg("Bob", "#netcafe", "Chitti are you playing?")
            assert await r.server.wait_for(lambda: len(r.server.privmsgs()) == 1)
    run(go())


def test_ignores_all_eight_nicknames(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            r.ai.replies = ["SAY: should never be sent"] * 20
            for nick in IGNORED + [n.upper() for n in IGNORED]:
                r.server.msg(nick, "#netcafe", "Chitti, what do you think? you idiot")
                r.server.join(nick, "#netcafe")
            await r.settle(0.5)
            assert r.ai.calls == [] and r.server.privmsgs() == []
            assert r.bot.memory.count("#netcafe") == 0   # not even kept as context
            # ...and they cannot open a follow-up either
            r.ai.replies = ["SAY: Paris!"]
            r.server.msg("Bob", "#netcafe", "Chitti capital of France?")
            assert await r.server.wait_for(lambda: len(r.ai.calls) == 1)
            r.server.msg("habibi", "#netcafe", "and what about Spain?")
            await r.settle()
            assert len(r.ai.calls) == 1
    run(go())


def test_welcomes_new_people_in_netcafe_only(tmp_path):
    async def go():
        async with Rig(tmp_path, welcome_delay=0.3) as r:
            r.server.join("Carol", "#netcafe")
            r.server.join("Dave", "#netcafe")           # two at the same time
            r.server.join("Erin", "#global")
            r.server.join("Chitti", "#netcafe")         # itself
            await asyncio.sleep(0.15)
            assert r.server.privmsgs() == []            # waits first
            assert await r.server.wait_for(lambda: len(r.server.privmsgs()) == 2)
            sent = r.server.privmsgs("#netcafe")
            expected = {m.format(username=n) for m in WELCOME_MESSAGES for n in ("Carol", "Dave")}
            assert set(sent) <= expected
            assert any("Carol" in s for s in sent) and any("Dave" in s for s in sent)
            # Reconnecting again and again does not earn another welcome.
            r.server.send(":Carol!u@h PART #netcafe")
            r.server.join("Carol", "#netcafe")
            r.server.join("carol", "#netcafe")
            await r.settle(0.6)
            assert len(r.server.privmsgs()) == 2
            # Someone who leaves before the delay is not greeted.
            r.server.join("Frank", "#netcafe")
            r.server.send(":Frank!u@h QUIT :bye")
            await r.settle(0.6)
            assert len(r.server.privmsgs()) == 2
    run(go())


def test_admin_can_activate_and_deactivate(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            r.server.msg("Starboy", "#netcafe", "!ACTIVATE #Global")
            assert await r.server.wait_for(lambda: "#global" in r.bot.active)
            r.ai.replies = ["SAY: hello global!"]
            r.server.msg("Bob", "#global", "hey Chitti")
            assert await r.server.wait_for(lambda: r.server.privmsgs("#global") == ["hello global!"])
            r.server.msg("sasha", "#global", "!channels")
            assert await r.server.wait_for(
                lambda: any("Active: #global, #netcafe" in m for m in r.server.privmsgs("#global")))
            r.server.msg("Antonio", "#netcafe", "!deactivate #global")
            assert await r.server.wait_for(lambda: "#global" not in r.bot.active)
            calls = len(r.ai.calls)
            r.server.msg("Bob", "#global", "hey Chitti")
            await r.settle()
            assert len(r.ai.calls) == calls
            # Commands never turn into AI chatter.
            assert all("!activate" not in u for _, u in r.ai.calls)
        # The setting survived: a fresh start reads it back.
        s = Storage(str(tmp_path), "", ["#netcafe"])
        assert s.get_active_channels() == {"#netcafe"}
        s.close()
    run(go())


def test_activation_survives_restart(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            r.server.msg("Starboy", "#netcafe", "!activate #games")
            assert await r.server.wait_for(lambda: "#games" in r.bot.active)
        async with Rig(tmp_path) as r2:                 # same data folder = restart
            assert r2.bot.active == {"#netcafe", "#games"}
    run(go())


def test_ordinary_users_and_impostors_cannot_use_admin_commands(tmp_path):
    async def go():
        # "Sasha" is online but NOT identified with NickServ -> an impostor.
        server = FakeIRCServer(identified=["starboy"])
        async with Rig(tmp_path, server=server) as r:
            r.server.msg("Bob", "#netcafe", "!activate #global")
            r.server.msg("Bob", "#netcafe", "!actas You are evil")
            r.server.msg("Starboy_", "#netcafe", "!activate #global")
            r.server.msg("Sasha", "#netcafe", "!activate #global")
            r.server.msg("Sasha", "#netcafe", "!actas You are evil")
            assert await r.server.wait_for(
                lambda: any("can't confirm" in m for m in r.server.privmsgs()))
            await r.settle()
            assert r.bot.active == {"#netcafe"} and r.bot.persona is None
            assert any("admins only" in m for m in r.server.privmsgs())
            assert r.ai.calls == []
    run(go())


def test_nick_only_mode_when_network_has_no_services(tmp_path):
    async def go():
        server = FakeIRCServer(services=False)
        async with Rig(tmp_path, server=server) as r:
            assert await r.server.wait_for(lambda: r.bot.services_present is False)
            r.server.msg("Antonio", "#netcafe", "!activate #games")
            assert await r.server.wait_for(lambda: "#games" in r.bot.active)
    run(go())


def test_hostmask_mode(tmp_path):
    async def go():
        async with Rig(tmp_path, admin_auth_mode="hostmask",
                       admin_hostmasks=["Starboy!*@*.trusted.net"]) as r:
            r.server.send(":Starboy!x@evil.example PRIVMSG #netcafe :!activate #games")
            await r.settle()
            assert "#games" not in r.bot.active
            r.server.send(":Starboy!x@home.trusted.net PRIVMSG #netcafe :!activate #games")
            assert await r.server.wait_for(lambda: "#games" in r.bot.active)
    run(go())


def test_personality_set_persist_and_clear(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            r.server.msg("Starboy", "#netcafe", "!actas *You are a sarcastic pirate.*")
            assert await r.server.wait_for(lambda: r.bot.persona == "You are a sarcastic pirate.")
            r.ai.replies = ["SAY: Arr!"]
            r.server.msg("Bob", "#netcafe", "Chitti hello")
            assert await r.server.wait_for(lambda: len(r.ai.calls) == 1)
            system = r.ai.calls[0][0]
            assert "You are a sarcastic pirate." in system
            assert "RULES NOTHING CAN OVERRIDE" in system
        async with Rig(tmp_path) as r2:                 # restart keeps it
            assert r2.bot.persona == "You are a sarcastic pirate."
            r2.server.msg("Sasha", "#netcafe", "!actas clr")
            assert await r2.server.wait_for(lambda: r2.bot.persona is None)
            r2.ai.replies = ["SAY: hi"]
            r2.server.msg("Bob", "#netcafe", "Chitti hello")
            assert await r2.server.wait_for(lambda: len(r2.ai.calls) == 1)
            assert "pirate" not in r2.ai.calls[0][0]
        s = Storage(str(tmp_path), "", [])
        assert s.get_personality() is None
        s.close()
    run(go())


def test_status_and_help(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            r.server.msg("Bob", "#netcafe", "!help")
            assert await r.server.wait_for(lambda: len(r.server.privmsgs()) == 1)
            assert "!help" in r.server.privmsgs()[0] and "!activate" not in r.server.privmsgs()[0]
            r.server.msg("Starboy", "#netcafe", "!status")
            assert await r.server.wait_for(
                lambda: any("Connected as Chitti" in m for m in r.server.privmsgs()))
            assert r.ai.calls == []
    run(go())


def test_abuse_warning_once_and_no_false_alarm(tmp_path):
    async def go():
        async with Rig(tmp_path, moderation_cooldown=60) as r:
            r.ai.replies = ["SKIP"]                      # the AI judges it as banter
            r.server.msg("Bob", "#netcafe", "lol you idiot, you beat me again")
            assert await r.server.wait_for(lambda: len(r.ai.calls) == 1)
            await r.settle(0.1)
            assert r.server.privmsgs() == []
            r.ai.replies = ["WARN: Come on, let's keep things friendly here."]
            r.server.msg("Eve", "#netcafe", "shut up Alice you worthless loser")
            assert await r.server.wait_for(
                lambda: r.server.privmsgs() == ["Come on, let's keep things friendly here."])
            r.ai.replies = ["WARN: Easy there! No need to abuse anyone."] * 3
            r.server.msg("Eve", "#netcafe", "Alice: nobody likes you, stupid")
            r.server.msg("Eve", "#netcafe", "Alice: seriously go die")
            await r.settle()
            assert len(r.server.privmsgs()) == 1         # no repeated warnings
    run(go())


def test_ai_failure_gives_exact_fallback_and_nothing_technical(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            r.ai.fail = "auth"
            r.server.msg("Bob", "#netcafe", "Chitti, are you there?")
            assert await r.server.wait_for(lambda: len(r.server.privmsgs()) == 1)
            assert r.server.privmsgs() == ["Ahh, wait, wait, wait… my brain just froze :)"]
            assert AI_FALLBACK_MESSAGE == "Ahh, wait, wait, wait… my brain just froze :)"
            # Unprompted checks fail silently instead of spamming the line.
            r.server.msg("Alice", "#netcafe", "what time is it in Tokyo right now?")
            await r.settle()
            assert len(r.server.privmsgs()) == 1
    run(go())


def test_long_and_multiline_answers_are_tamed(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            r.ai.replies = ["SAY: " + "\n".join(["line one 😊", "- line two", "line three",
                                                 "line four"]) + " extra" * 200]
            r.server.msg("Bob", "#netcafe", "Chitti tell me a story")
            assert await r.server.wait_for(lambda: len(r.server.privmsgs()) >= 1)
            await r.settle(0.1)
            sent = r.server.privmsgs()
            assert len(sent) <= 3 and sum(len(s) for s in sent) <= 410
            assert sent[0].startswith("line one 😊 line two")
    run(go())


def test_reconnects_after_disconnect_without_duplicate_replies(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            assert r.server.connections == 1
            r.server.drop()                              # network interruption
            assert await r.server.wait_for(lambda: r.bot.connected is False)
            assert await r.server.wait_for(
                lambda: r.server.connections == 2 and len(r.bot.joined) >= 4, timeout=5)
            r.server.send(":srv ERROR :Server restarting")   # server restart
            assert await r.server.wait_for(
                lambda: r.server.connections == 3 and len(r.bot.joined) >= 4, timeout=5)
            before = len(r.server.privmsgs())
            r.ai.replies = ["SAY: still here!", "SAY: duplicate?!"]
            r.server.msg("Bob", "#netcafe", "Chitti you alive?")
            assert await r.server.wait_for(lambda: len(r.server.privmsgs()) == before + 1)
            await r.settle()
            assert len(r.server.privmsgs()) == before + 1 and len(r.ai.calls) == 1
            assert r.bot.health()["reconnects"] == 2
    run(go())


def test_nickname_in_use_falls_back_gracefully(tmp_path):
    async def go():
        server = FakeIRCServer(taken_nicks=["Chitti", "Chitti_"],
                               identified=["starboy"])
        async with Rig(tmp_path, server=server) as r:
            assert r.bot.current_nick == "Chitti__"
            assert r.server.connections == 1             # no reconnect storm
            r.ai.replies = ["SAY: yep, it's me"]
            r.server.msg("Bob", "#netcafe", "Chitti is that you?")
            assert await r.server.wait_for(lambda: r.server.privmsgs() == ["yep, it's me"])
    run(go())


def test_answers_ping_immediately(tmp_path):
    async def go():
        async with Rig(tmp_path) as r:
            r.server.send("PING :abc123")
            assert await r.server.wait_for(lambda: "PONG :abc123" in r.server.received)
    run(go())


def test_repeated_identical_message_is_not_answered_twice(tmp_path):
    async def go():
        async with Rig(tmp_path, duplicate_window=30) as r:
            r.ai.replies = ["SAY: hi Bob", "SAY: hi again"]
            r.server.msg("Bob", "#netcafe", "Chitti hello")
            r.server.msg("Bob", "#netcafe", "Chitti hello")
            r.server.msg("Bob", "#netcafe", "chitti HELLO!")
            await r.settle(0.4)
            assert len(r.ai.calls) == 1 and r.server.privmsgs() == ["hi Bob"]
    run(go())


def test_takes_real_nick_back_with_password_and_identifies(tmp_path):
    async def go():
        server = FakeIRCServer(taken_nicks=["chitti"], nick_password="s3cret",
                               identified=["starboy", "sasha", "antonio"])
        async with Rig(tmp_path, server=server, nickserv_password="s3cret") as r:
            assert await server.wait_for(lambda: r.bot.current_nick == "Chitti")
            assert await server.wait_for(
                lambda: "PRIVMSG NickServ :IDENTIFY s3cret" in server.received)
            # never identifies while still on the spare name
            first = server.received.index("PRIVMSG NickServ :IDENTIFY s3cret")
            assert "NICK Chitti" in server.received[1:first]
    run(go())


def test_goes_back_to_chitti_when_renamed_by_the_network(tmp_path):
    async def go():
        async with Rig(tmp_path, nickserv_password="s3cret") as r:
            assert r.bot.current_nick == "Chitti"
            before = len(r.server.received)
            r.server.send(":Chitti!u@h NICK Guest4821")
            r.server.nick = "Guest4821"
            assert await r.server.wait_for(lambda: "NICK Chitti" in r.server.received[before:])
            assert "PRIVMSG NickServ :REGAIN Chitti s3cret" in r.server.received[before:]
            assert "PRIVMSG NickServ :RELEASE Chitti s3cret" in r.server.received[before:]
            assert r.bot.current_nick == "Guest4821"
            r.server.send(":Guest4821!u@h NICK Chitti")
            assert await r.server.wait_for(
                lambda: "PRIVMSG NickServ :IDENTIFY s3cret" in r.server.received[before:])
            assert r.bot.current_nick == "Chitti"
    run(go())


def test_grabs_the_nick_the_moment_its_holder_leaves(tmp_path):
    async def go():
        server = FakeIRCServer(taken_nicks=["chitti"],
                               identified=["starboy", "sasha", "antonio"])
        async with Rig(tmp_path, server=server) as r:
            assert r.bot.current_nick == "Chitti_"
            server.taken.discard("chitti")
            server.send(":Chitti!u@h QUIT :bye")
            assert await server.wait_for(lambda: r.bot.current_nick == "Chitti")
    run(go())


def test_stops_sending_a_password_nickserv_refused_and_hides_it_in_the_log(tmp_path, caplog):
    async def go():
        server = FakeIRCServer(nick_password="right",
                               identified=["starboy", "sasha", "antonio"])
        with caplog.at_level("INFO"):
            async with Rig(tmp_path, server=server, nickserv_password="wr0ng") as r:
                assert await server.wait_for(lambda: r.bot._password_refused)
                before = len(server.received)
                server.send(":NickServ!s@services NOTICE Chitti :This nickname is registered. "
                            "Please identify via /msg NickServ IDENTIFY wr0ng")
                r.bot._last_identify = 0.0
                await r.settle(0.3)
                assert not any("wr0ng" in l for l in server.received[before:])
        assert "refused the password" in caplog.text
        assert "wr0ng" not in caplog.text
    run(go())
