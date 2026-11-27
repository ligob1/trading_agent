import io
import json
import os
import stat
import tempfile
import unittest
import urllib.error

import _load  # noqa: F401
from scripts import notify_telegram as tgm
from scripts import secretstore, setup_secrets

TOKEN = "123456789:" + "A" * 35


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeTelegram:
    """Plays the Bot API: records requests, answers from a queue (or a default)."""

    def __init__(self, answers=None):
        self.answers = list(answers or [])
        self.requests = []

    def __call__(self, req, timeout=None):
        method = req.full_url.rsplit("/", 1)[-1]
        body = req.data
        if req.headers.get("Content-type", "").startswith("application/json"):
            body = json.loads(body.decode("utf-8"))
        self.requests.append((method, body, req.full_url))
        ans = self.answers.pop(0) if self.answers else {"ok": True, "result": {"message_id": len(self.requests)}}
        if isinstance(ans, Exception):
            raise ans
        return FakeResponse(json.dumps(ans).encode("utf-8"))


class Client(unittest.TestCase):
    def client(self, fake, **kw):
        return tgm.Telegram(TOKEN, "42", opener=fake, sleep=lambda s: None, **kw)

    def test_send_message(self):
        fake = FakeTelegram()
        ids = self.client(fake).send_message("hello")
        self.assertEqual(ids, [1])
        method, body, _ = fake.requests[0]
        self.assertEqual(method, "sendMessage")
        self.assertEqual(body["chat_id"], "42")
        self.assertEqual(body["text"], "hello")
        self.assertNotIn("parse_mode", body)  # None values are dropped

    def test_long_messages_are_split_at_lines(self):
        fake = FakeTelegram()
        text = "\n".join("line %04d %s" % (i, "x" * 90) for i in range(100))
        ids = self.client(fake).send_message(text)
        self.assertGreater(len(ids), 1)
        self.assertTrue(all(len(b["text"]) <= tgm.LIMIT for _, b, _ in fake.requests))
        self.assertEqual("\n".join(b["text"] for _, b, _ in fake.requests), text)

    def test_retries_on_rate_limit(self):
        fake = FakeTelegram([{"ok": False, "error_code": 429, "parameters": {"retry_after": 1}},
                             {"ok": True, "result": {"message_id": 7}}])
        self.assertEqual(self.client(fake).send_message("x"), [7])
        self.assertEqual(len(fake.requests), 2)

    def test_errors_never_show_the_token(self):
        fake = FakeTelegram([{"ok": False, "error_code": 401, "description": "Unauthorized " + TOKEN}])
        with self.assertRaises(tgm.TelegramError) as cm:
            self.client(fake).send_message("x")
        self.assertNotIn(TOKEN, str(cm.exception))
        fake = FakeTelegram([urllib.error.URLError("boom at /bot%s/sendMessage" % TOKEN)] * 4)
        with self.assertRaises(tgm.TelegramError) as cm:
            self.client(fake).send_message("x")
        self.assertNotIn(TOKEN, str(cm.exception))

    def test_send_document_is_multipart(self):
        fake = FakeTelegram()
        with tempfile.NamedTemporaryFile("w", suffix=".html", delete=False) as fh:
            fh.write("<h1>report</h1>")
        try:
            self.client(fake).send_document(fh.name, caption="monthly")
        finally:
            os.unlink(fh.name)
        method, body, _ = fake.requests[0]
        self.assertEqual(method, "sendDocument")
        self.assertIn(b"<h1>report</h1>", body)
        self.assertIn(b'name="caption"', body)

    def test_escape_html(self):
        self.assertEqual(tgm.escape_html("P/E <25 & rising"), "P/E &lt;25 &amp; rising")

    def test_dry_run_prints(self):
        out = io.StringIO()
        tgm.DryRun(out).send_message("hi")
        self.assertIn("hi", out.getvalue())


class Secrets(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.path = os.path.join(self.dir, "trader", "secrets.env")

    def test_round_trip_with_private_permissions(self):
        secretstore.save({"TELEGRAM_BOT_TOKEN": TOKEN, "SEC_USER_AGENT": "Jane Doe jane@example.com"}, self.path)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(self.path)).st_mode), 0o700)
        vals = secretstore.load(self.path, required=("TELEGRAM_BOT_TOKEN",))
        self.assertEqual(vals["SEC_USER_AGENT"], "Jane Doe jane@example.com")

    def test_refuses_a_file_others_can_read(self):
        secretstore.save({"A": "b"}, self.path)
        os.chmod(self.path, 0o644)
        with self.assertRaises(secretstore.SecretsError):
            secretstore.load(self.path)

    def test_missing_values_are_reported(self):
        with self.assertRaises(secretstore.SecretsError):
            secretstore.load(self.path, required=("TELEGRAM_CHAT_ID",))
        self.assertEqual(secretstore.load(self.path), {})

    def test_redact(self):
        self.assertEqual(secretstore.redact("token " + TOKEN, {"t": TOKEN}), "token <redacted>")


class Setup(unittest.TestCase):
    def updates(self):
        return [{"update_id": 10, "message": {"chat": {"id": 555, "type": "private", "first_name": "Jane"}}},
                {"update_id": 11, "message": {"chat": {"id": -99, "type": "group", "title": "x"}}}]

    def test_validators(self):
        self.assertTrue(setup_secrets.valid_token(TOKEN))
        self.assertFalse(setup_secrets.valid_token("abc"))
        self.assertTrue(setup_secrets.valid_user_agent("Jane Doe jane@example.com"))
        self.assertFalse(setup_secrets.valid_user_agent("jane@example.com"))

    def test_private_chats_only(self):
        self.assertEqual(setup_secrets.private_chats(self.updates()), [(555, "Jane")])

    def test_full_setup_flow(self):
        path = os.path.join(tempfile.mkdtemp(), "secrets.env")
        fake = FakeTelegram([{"ok": True, "result": {"username": "trademesignalbot"}},  # getMe
                             {"ok": True, "result": self.updates()},                   # getUpdates
                             {"ok": True, "result": []},                               # mark read
                             {"ok": True, "result": {"message_id": 1}}])               # test message
        answers = iter(["Jane Doe jane@example.com", ""])
        out = []
        rc = setup_secrets.main(["--secrets", path], input_fn=lambda p: next(answers),
                                getpass_fn=lambda p: TOKEN,
                                client_factory=lambda tok: tgm.Telegram(tok, opener=fake, sleep=lambda s: None),
                                out=out.append)
        self.assertEqual(rc, 0, out)
        vals = secretstore.load(path)
        self.assertEqual(vals["TELEGRAM_CHAT_ID"], "555")
        self.assertEqual(vals["TELEGRAM_BOT_TOKEN"], TOKEN)
        self.assertEqual([m for m, _, _ in fake.requests], ["getMe", "getUpdates", "getUpdates", "sendMessage"])
        self.assertEqual(fake.requests[2][1]["offset"], 12)  # old updates acknowledged
        self.assertFalse(any(TOKEN in line for line in out))   # never printed


if __name__ == "__main__":
    unittest.main()
