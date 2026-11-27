"""Send messages and files to your Telegram chat, standard library only.

The bot token is read from the secrets file and never appears in output or errors.

    python3 -m scripts.notify_telegram --test               # sends a test message
    python3 -m scripts.notify_telegram --text "hello"       # sends a message
    python3 -m scripts.notify_telegram --file report.html   # sends a file
    python3 -m scripts.notify_telegram --dry-run --text hi  # prints instead of sending
"""

import argparse
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.request
import uuid

from . import secretstore

API = "https://api.telegram.org"
LIMIT = 4096  # Telegram's maximum message length, in characters


class TelegramError(Exception):
    pass


def escape_html(text):
    """Escape text for parse_mode=HTML (Telegram accepts only &lt; &gt; &amp; entities)."""
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def split_message(text, limit=LIMIT):
    """Split text at line breaks so no part is longer than `limit` characters."""
    parts, cur = [], ""
    for line in str(text).split("\n"):
        while len(line) > limit:
            if cur:
                parts.append(cur)
                cur = ""
            parts.append(line[:limit])
            line = line[limit:]
        candidate = line if not cur else cur + "\n" + line
        if cur and len(candidate) > limit:
            parts.append(cur)
            cur = line
        else:
            cur = candidate
    if cur or not parts:
        parts.append(cur)
    return parts


def _multipart(fields, files):
    """Encode form fields and files as multipart/form-data. files: {field: (filename, bytes, mime)}."""
    boundary = uuid.uuid4().hex
    out = []
    for k, v in fields.items():
        out.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                    % (boundary, k, v)).encode("utf-8"))
    for k, (name, data, mime) in files.items():
        out.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\n"
                    "Content-Type: %s\r\n\r\n" % (boundary, k, name.replace('"', ""), mime)).encode("utf-8"))
        out.append(data)
        out.append(b"\r\n")
    out.append(("--%s--\r\n" % boundary).encode("utf-8"))
    return b"".join(out), "multipart/form-data; boundary=%s" % boundary


class Telegram:
    """Minimal Bot API client. `opener` and `sleep` can be replaced in tests."""

    def __init__(self, token, chat_id=None, api=API, opener=None, timeout=20, sleep=time.sleep, retries=3):
        self.token = token
        self.chat_id = chat_id
        self.api = api.rstrip("/")
        self.opener = opener or urllib.request.urlopen
        self.timeout = timeout
        self.sleep = sleep
        self.retries = retries

    def _redact(self, text):
        return secretstore.redact(text, {"token": self.token})

    def call(self, method, params=None, files=None):
        url = "%s/bot%s/%s" % (self.api, self.token, method)
        params = {k: v for k, v in (params or {}).items() if v is not None}
        for attempt in range(self.retries + 1):
            if files:
                fields = {k: (json.dumps(v) if isinstance(v, (list, dict)) else v) for k, v in params.items()}
                data, ctype = _multipart(fields, files)
            else:
                data, ctype = json.dumps(params).encode("utf-8"), "application/json"
            req = urllib.request.Request(url, data=data, headers={"Content-Type": ctype}, method="POST")
            try:
                with self.opener(req, timeout=self.timeout) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                try:
                    body = json.loads(e.read().decode("utf-8"))
                except Exception:
                    body = {"ok": False, "error_code": e.code, "description": "HTTP %d" % e.code}
            except (urllib.error.URLError, OSError, ValueError) as e:
                if attempt < self.retries:
                    self.sleep(2 ** attempt)
                    continue
                raise TelegramError(self._redact("network error calling %s: %s" % (method, e)))
            if body.get("ok"):
                return body.get("result")
            code = body.get("error_code") or 0
            wait = (body.get("parameters") or {}).get("retry_after")
            if attempt < self.retries and (code == 429 or code >= 500):
                self.sleep(min(int(wait or 2 ** attempt), 60))
                continue
            raise TelegramError(self._redact("Telegram %s failed: %s %s" % (method, code, body.get("description"))))
        raise TelegramError("Telegram %s failed after retries" % method)  # pragma: no cover

    def get_me(self):
        return self.call("getMe")

    def get_updates(self, offset=None, timeout=0):
        return self.call("getUpdates", {"offset": offset, "timeout": timeout, "allowed_updates": ["message"]}) or []

    def send_message(self, text, parse_mode=None, chat_id=None, silent=False):
        """Send text (split if longer than Telegram allows). Returns the message ids."""
        chat = chat_id or self.chat_id
        if not chat:
            raise TelegramError("no chat id: %s" % secretstore.SETUP_HINT)
        ids = []
        for part in split_message(text):
            res = self.call("sendMessage", {"chat_id": chat, "text": part, "parse_mode": parse_mode,
                                            "disable_web_page_preview": True, "disable_notification": silent})
            ids.append((res or {}).get("message_id"))
        return ids

    def send_document(self, path, caption=None, chat_id=None):
        chat = chat_id or self.chat_id
        if not chat:
            raise TelegramError("no chat id: %s" % secretstore.SETUP_HINT)
        with open(path, "rb") as fh:
            data = fh.read()
        name = os.path.basename(path)
        mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
        res = self.call("sendDocument", {"chat_id": chat, "caption": (caption or "")[:1024] or None},
                        files={"document": (name, data, mime)})
        return (res or {}).get("message_id")


def from_secrets(path=None, **kw):
    """A client for your chat, built from the secrets file."""
    values = secretstore.load(path, required=(secretstore.TELEGRAM_TOKEN, secretstore.TELEGRAM_CHAT))
    return Telegram(values[secretstore.TELEGRAM_TOKEN], values[secretstore.TELEGRAM_CHAT], **kw)


class DryRun:
    """Stands in for Telegram: prints what would be sent."""

    def __init__(self, out=None):
        self.out = out or sys.stdout
        self.sent = []

    def send_message(self, text, parse_mode=None, chat_id=None, silent=False):
        self.sent.append(text)
        print("----- Telegram (dry run) -----\n%s\n------------------------------" % text, file=self.out)
        return [None]

    def send_document(self, path, caption=None, chat_id=None):
        self.sent.append("[file] %s" % path)
        print("----- Telegram file (dry run): %s  %s" % (path, caption or ""), file=self.out)
        return None


def main(argv=None):
    ap = argparse.ArgumentParser(description="Send a message or file to your Telegram chat.")
    ap.add_argument("--test", action="store_true", help="send a test message")
    ap.add_argument("--text", help="message text")
    ap.add_argument("--file", help="a file to send")
    ap.add_argument("--dry-run", action="store_true", help="print instead of sending")
    ap.add_argument("--secrets", help="secrets file (default ~/.config/trader/secrets.env)")
    a = ap.parse_args(argv)
    if not (a.test or a.text or a.file):
        ap.error("nothing to send: use --test, --text or --file")
    try:
        tg = DryRun() if a.dry_run else from_secrets(a.secrets)
        if a.test:
            tg.send_message("trading_agent test message: Telegram works.")
        if a.text:
            tg.send_message(a.text)
        if a.file:
            tg.send_document(a.file)
    except (TelegramError, secretstore.SecretsError, OSError) as e:
        print("notify_telegram: %s" % e, file=sys.stderr)
        return 1
    if not a.dry_run:
        print("Sent.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
