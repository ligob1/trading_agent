"""The secrets file: ~/.config/trader/secrets.env, KEY=value lines, mode 600.

It holds the Telegram bot token, your Telegram chat id and the SEC User-Agent. It is never in the repo, and no code
prints its values: use `redact()` on any text that might contain one.
"""

import os
import stat

from . import paths

TELEGRAM_TOKEN = "TELEGRAM_BOT_TOKEN"
TELEGRAM_CHAT = "TELEGRAM_CHAT_ID"
SEC_UA = "SEC_USER_AGENT"
KEYS = (TELEGRAM_TOKEN, TELEGRAM_CHAT, SEC_UA)

SETUP_HINT = "run `python3 -m scripts.setup_secrets`"


class SecretsError(Exception):
    pass


def load(path=None, required=()):
    """Read the secrets file. Missing file -> {} unless `required` names keys that must be there."""
    path = path or paths.SECRETS
    if not os.path.isfile(path):
        if required:
            raise SecretsError("no secrets file at %s: %s" % (path, SETUP_HINT))
        return {}
    if os.stat(path).st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise SecretsError("%s can be read by other users: run `chmod 600 %s`" % (path, path))
    values = {}
    with open(path, encoding="utf-8") as fh:
        for n, raw in enumerate(fh, 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            if "=" not in line:
                raise SecretsError("%s line %d is not KEY=value" % (path, n))
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            values[key] = value
    missing = [k for k in required if not values.get(k)]
    if missing:
        raise SecretsError("%s is missing %s: %s" % (path, ", ".join(missing), SETUP_HINT))
    return values


def save(values, path=None):
    """Write the file atomically with mode 600 (its folder gets mode 700). Returns the path."""
    path = path or paths.SECRETS
    folder = os.path.dirname(path)
    if not os.path.isdir(folder):
        os.makedirs(folder, mode=0o700)
        os.chmod(folder, 0o700)
    for k, v in values.items():
        if "\n" in str(v) or "\r" in str(v) or "=" in str(k):
            raise SecretsError("refusing to write a malformed entry for %s" % k)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("# trading_agent secrets, written by scripts.setup_secrets. Keep this file private.\n")
            for k in sorted(values):
                fh.write("%s=%s\n" % (k, values[k]))
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return path


def redact(text, values):
    """Replace every secret-looking value (8+ characters) in `text` with <redacted>."""
    text = str(text)
    for v in sorted((str(v) for v in values.values() if v), key=len, reverse=True):
        if len(v) >= 8:
            text = text.replace(v, "<redacted>")
    return text
