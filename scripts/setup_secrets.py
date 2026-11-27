"""One-time setup: stores your Telegram bot token, your chat id and the SEC User-Agent in the secrets file.

The token is typed with hidden input and is never printed. Run it on the server, in your own terminal:

    python3 -m scripts.setup_secrets             # everything
    python3 -m scripts.setup_secrets --only telegram
    python3 -m scripts.setup_secrets --only sec
"""

import argparse
import getpass
import re
import sys

from . import secretstore
from .notify_telegram import Telegram, TelegramError

TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$")
UA_RE = re.compile(r"^\S.*\s\S+@\S+\.\S+$")


def valid_token(token):
    return bool(TOKEN_RE.match(token or ""))


def valid_user_agent(ua):
    """SEC wants a name and an email: "Your Name you@example.com"."""
    return bool(UA_RE.match((ua or "").strip()))


def private_chats(updates):
    """Distinct private chats that wrote to the bot, newest first: [(chat_id, name)]."""
    seen, out = set(), []
    for u in sorted(updates or [], key=lambda u: u.get("update_id", 0), reverse=True):
        chat = (u.get("message") or {}).get("chat") or {}
        if chat.get("type") != "private" or chat.get("id") in seen:
            continue
        seen.add(chat["id"])
        name = " ".join(x for x in (chat.get("first_name"), chat.get("last_name")) if x) or chat.get("username") or "?"
        out.append((chat["id"], name))
    return out


def _ask_user_agent(current, input_fn, out):
    hint = " [%s]" % current if current else ""
    while True:
        ua = input_fn("SEC User-Agent, your name and email (\"Your Name you@example.com\")%s: " % hint).strip()
        if not ua and current:
            return current
        if valid_user_agent(ua):
            return ua
        out("That needs a name, a space and an email address, for example: Jane Doe jane@example.com")


def _ask_telegram(input_fn, getpass_fn, client_factory, out, tries=5):
    token = getpass_fn("Telegram bot token from @BotFather (input hidden): ").strip()
    if not valid_token(token):
        raise TelegramError("that doesn't look like a bot token (digits, a colon, then 30+ letters/digits)")
    client = client_factory(token)
    me = client.get_me() or {}
    bot = me.get("username", "your bot")
    out("Connected to @%s." % bot)
    out("Now open Telegram, send any message (for example /start) to @%s, then come back here." % bot)
    for _ in range(tries):
        input_fn("Press Enter after you've sent the message... ")
        updates = client.get_updates()
        chats = private_chats(updates)
        if chats:
            break
        out("No message has reached the bot yet. Send one to @%s and press Enter again." % bot)
    else:
        raise TelegramError("no message reached the bot; run this again when you've sent one")
    if len(chats) == 1:
        chat_id, name = chats[0]
    else:
        for i, (cid, name) in enumerate(chats, 1):
            out("  %d. %s" % (i, name))
        pick = input_fn("Which one is you? Number: ").strip()
        if not pick.isdigit() or not 1 <= int(pick) <= len(chats):
            raise TelegramError("no chat picked")
        chat_id, name = chats[int(pick) - 1]
    out("Found your chat with %s." % name)
    last = max(u.get("update_id", 0) for u in updates)
    client.get_updates(offset=last + 1)  # mark these as read, so they aren't taken as bot commands later
    return token, str(chat_id), client


def main(argv=None, input_fn=input, getpass_fn=getpass.getpass, client_factory=Telegram, out=print):
    ap = argparse.ArgumentParser(description="Store the Telegram token, your chat id and the SEC User-Agent.")
    ap.add_argument("--only", choices=["telegram", "sec"], help="set just one part")
    ap.add_argument("--secrets", help="secrets file (default ~/.config/trader/secrets.env)")
    a = ap.parse_args(argv)
    try:
        values = secretstore.load(a.secrets)
        if a.only in (None, "sec"):
            values[secretstore.SEC_UA] = _ask_user_agent(values.get(secretstore.SEC_UA), input_fn, out)
        client = None
        if a.only in (None, "telegram"):
            token, chat_id, client = _ask_telegram(input_fn, getpass_fn, client_factory, out)
            values[secretstore.TELEGRAM_TOKEN] = token
            values[secretstore.TELEGRAM_CHAT] = chat_id
        path = secretstore.save(values, a.secrets)
        out("Saved to %s (readable only by you)." % path)
        if client is not None:
            client.chat_id = values[secretstore.TELEGRAM_CHAT]
            client.send_message("trading_agent is connected. Signals will arrive in this chat.")
            out("A test message is on its way to your Telegram.")
    except (TelegramError, secretstore.SecretsError, OSError) as e:
        out("setup_secrets: %s" % e)
        return 1
    except (KeyboardInterrupt, EOFError):
        out("\nStopped; nothing was saved.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
