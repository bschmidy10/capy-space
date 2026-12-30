"""Tell me when (app/alerts.py): what counts as a request, what sets an alert off, and what Capy refuses to watch."""
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

import alertroutes  # noqa: E402
import alerts  # noqa: E402

PAGE = "https://shop.example/headphones"


def page(*blocks, price=None, title="Headphones"):
    return {"url": PAGE, "title": title, "blocks": list(blocks), "text": "\n".join(blocks),
            "price": {"value": price, "currency": "$"} if price is not None else None}


class Requests(unittest.TestCase):
    def test_requests_to_watch(self):
        for q, url, kind, say in (
                (f"Tell me when {PAGE} drops below $200", PAGE, "below", "the price drops to $200 or less"),
                (f"let me know when the price on {PAGE} goes under 1,299.50", PAGE, "below", "the price drops to $1,299.50 or less".replace("$", "")),
                (f"Hey Capy, can you tell me when {PAGE} changes?", PAGE, "change", "it changes"),
                (f"watch {PAGE}", PAGE, "change", "it changes"),
                (f"watch {PAGE} and tell me when it says “In stock”", PAGE, "text", "it says “In stock”"),
                ("tell me when example.com/status says Operational", "https://example.com/status", "text", "it says “Operational”"),
                ("tell me when this page changes", None, "change", "this page changes"),
                ("let me know when the export finishes", None, "judge", "the export finishes"),
                ("notify me when my video render is done", None, "judge", "my video render is done"),
                ("tell me when this is back in stock", None, "judge", "this is back in stock"),
                ("tell me when the price drops", None, "cheaper", "the price drops"),
                ("tell me when this goes above 90%", None, "judge", "this goes above 90%"),
                ("tell me when “Out of stock” disappears from this page", None, "gone", "“Out of stock” is gone")):
            with self.subTest(q):
                wish = alerts.parse(q)
                self.assertIsNotNone(wish)
                self.assertEqual((wish["url"], wish["condition"]["kind"]), (url, kind))
                self.assertIn(wish["condition"]["say"], (say, "it changes"))

    def test_ordinary_questions_are_not_alerts(self):
        for q in ("tell me when the Lakers play next", "tell me when Rome was founded", "let me know if you have questions",
                  "tell me when this invoice is due", "tell me when this email was sent", "tell me if this says anything about parking",
                  "watch a movie with me", "monitor recommendations under $300", "tell me about https://example.com",
                  "when does the store open?", "remind me when I promised to call Dana", "tell me when the war ended",
                  "summarize this page", "", "tell me when the seasons change"):
            with self.subTest(q):
                self.assertIsNone(alerts.parse(q))

    def test_numbers_and_prices(self):
        for raw, value in (("1,299.00", 1299), ("1.299,00", 1299), ("249", 249), ("1,299", 1299), ("19.5", 19.5)):
            self.assertEqual(alerts.number(raw), value)
        declared = '<script type="application/ld+json">{"offers":{"price":"249.99","priceCurrency":"USD"}}</script>'
        self.assertEqual(alerts.page_price(declared, "Was $300"), {"value": 249.99, "currency": "USD"})
        self.assertEqual(alerts.shown_price("Now 1.299,00 € incl. VAT"), {"value": 1299.0, "currency": "€"})
        self.assertIsNone(alerts.shown_price("Version 14.2"))


class Watching(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir, self.told, self.asked = Path(folder.name), [], []
        self.window = {"hwnd": 7, "pid": 3, "app": "Export", "title": "Exporting"}
        self.state, self.lines, self.quiet, self.verdict = dict(self.window), ["Exporting 10%"], False, {"happened": False, "quote": ""}
        self.excluded = None
        self.store = alerts.Alerts(self.dir, {
            "encrypt": lambda b: b"sealed" + b[::-1], "decrypt": lambda b: b[6:][::-1], "window": lambda hwnd: self.state,
            "read": lambda win: self.lines, "ask": self.ask, "notify": self.notify, "excluded": lambda win: self.excluded,
            "slow": lambda: False})
        self.pages = patch.object(alerts, "fetch_page")
        self.fetch = self.pages.start()
        self.addCleanup(self.pages.stop)
        shield = patch.object(alerts.shieldpolicy, "enabled", return_value=False)
        self.shield = shield.start()
        self.addCleanup(shield.stop)

    def ask(self, system, text):
        self.asked.append(json.loads(text))
        return "Sure: " + json.dumps(self.verdict)

    def notify(self, alert):
        if not self.quiet:
            self.told.append(alert)
        return not self.quiet

    def look(self):
        """Everything that is due now, as if its time had come."""
        for row in self.store._load():
            row["due"] = 0
        self.store.tick()
        return self.store.all()[0]

    def start(self, q, window=None):
        return self.store.start(alerts.parse(q), window)

    def test_a_price_drop_fires_once_after_a_second_look(self):
        self.fetch.return_value = page("Headphones", price=249)
        alert = self.start(f"tell me when {PAGE} drops below $200")
        self.assertIn("It's $249 now", alerts.started_text(alert))
        self.assertEqual(self.look()["state"], "on")
        self.fetch.return_value = page("Headphones", price=189)
        self.assertEqual(self.look()["state"], "on")  # seen once
        fired = self.look()
        self.assertEqual((fired["state"], fired["found"]), ("fired", "Now $189"))
        self.look()
        self.assertEqual(len(self.told), 1)
        self.assertEqual(alerts.told(self.told[0]), ("Headphones", "You asked me to tell you when the price drops to $200 or less. Now $189"))

    def test_a_price_that_only_flickers_does_not_fire(self):
        self.fetch.return_value = page("Headphones", price=249)
        self.start(f"tell me when {PAGE} drops below $200")
        for price in (189, 249, 189, 249):
            self.fetch.return_value = page("Headphones", price=price)
            self.look()
        self.assertEqual(self.told, [])

    def test_words_in_a_title_count(self):
        want = {"kind": "text", "text": "Sold out", "say": "it says “Sold out”"}
        self.fetch.return_value = page("Lamp", "Free delivery", title="Lamp - Sold out")
        with self.assertRaisesRegex(alerts.AlertError, "already says"):
            self.store.watch_page(PAGE, dict(want))
        self.fetch.return_value = page("Lamp", "Free delivery", title="Lamp")
        self.store.watch_page(PAGE, dict(want))
        self.fetch.return_value = page("Lamp", "Free delivery", title="Lamp - Sold out")
        self.look()
        self.assertEqual(self.look()["found"], "Lamp - Sold out")
        with self.assertRaisesRegex(alerts.AlertError, "already says"):
            self.store.watch_window(self.window, {"kind": "text", "text": "Exporting", "say": "it says “Exporting”"})

    def test_a_new_title_is_not_a_page_change(self):
        self.fetch.return_value = page("Lamp", "Free delivery", title="Lamp")
        self.store.watch_page(PAGE, {"kind": "change", "say": "it changes"})
        self.fetch.return_value = page("Lamp", "Free delivery", title="(3) Lamp")
        self.look()
        self.assertEqual((self.look()["state"], self.told), ("on", []))

    def test_a_mac_window_alert_mentions_the_desktop(self):
        alert = {"target": "window", "label": "Export", "when": "it's done", "price": None}
        with patch.object(alerts.sys, "platform", "darwin"):
            self.assertIn("on the desktop you're using", alerts.started_text(alert))
        with patch.object(alerts.sys, "platform", "win32"):
            self.assertNotIn("desktop", alerts.started_text(alert))

    def test_what_is_already_so_is_said_right_away(self):
        self.fetch.return_value = page("In stock", price=150)
        for q in (f"tell me when {PAGE} drops below $200", f"tell me when {PAGE} says “in stock”"):
            with self.subTest(q), self.assertRaisesRegex(alerts.AlertError, "already"):
                self.start(q)
        self.fetch.return_value = page("No price here")
        with self.assertRaisesRegex(alerts.AlertError, "find a price"):
            self.start(f"tell me when {PAGE} drops below $200")
        self.assertEqual(self.store.all(), [])

    def test_page_changes_ignore_clocks_and_rotating_lines(self):
        self.fetch.side_effect = [page("Version 2.3", "Updated 5 minutes ago", "Offer 111"), page("Version 2.3", "Updated 5 minutes ago", "Offer 222")]
        self.start(f"tell me when {PAGE} changes")
        self.fetch.side_effect = None
        self.fetch.return_value = page("Version 2.3", "Updated 3 hours ago", "Offer 333")
        self.look()
        self.assertEqual(self.look()["state"], "on")
        self.fetch.return_value = page("Version 2.4", "Updated just now", "Offer 444")
        self.look()
        self.assertEqual(self.look()["found"], "Version 2.4")

    def test_the_model_judges_a_window_only_when_its_text_changed(self):
        self.start("let me know when the export finishes", self.window)
        self.look()
        self.look()
        self.assertEqual(len(self.asked), 1)
        self.lines, self.verdict = ["Export complete"], {"happened": True, "quote": "export complete"}
        self.look()
        fired = self.look()
        self.assertEqual((fired["state"], fired["found"]), ("fired", "Export complete"))
        self.assertEqual(self.asked[-1]["text_at_the_start"], "Exporting 10%")

    def test_a_window_that_closes_is_reported(self):
        self.start("tell me when the export finishes", self.window)
        self.state = "away"
        self.assertEqual(self.look()["trouble"], "away")
        self.state = None
        self.assertEqual(self.look()["state"], "closed")
        self.assertEqual(alerts.told(self.told[0])[0], "The window closed")

    def test_another_app_with_the_same_window_number_is_not_read(self):
        self.start("tell me when the export finishes", self.window)
        self.state = dict(self.window, pid=99, app="Mail")
        self.assertEqual(self.look()["state"], "closed")
        self.assertEqual(self.asked, [])

    def test_an_excluded_or_switched_window_is_not_read(self):
        self.fetch.side_effect = alerts.AlertError("needs a sign-in")
        browser = dict(self.window, app="Safari", title="Build 41 running", url="https://ci.example/41")
        self.start("tell me when this page changes", browser)
        self.assertEqual(self.store.all()[0]["target"], "window")  # Capy can't see that page by itself
        self.lines = ["Something else entirely", "Totally different words"]
        self.state = dict(browser, title="Bank")
        self.look()
        self.assertEqual(self.look()["trouble"], "away")
        self.state, self.excluded = dict(browser), "excluded site"
        self.look()
        self.assertEqual(self.look()["state"], "on")

    def test_a_tab_is_checked_as_a_page_only_if_capy_sees_the_same_page(self):
        browser = dict(self.window, app="Safari", title="Headphones – Shop", url=PAGE)
        self.fetch.return_value = page("Sign in to continue", title="Log in")
        self.start("tell me when this page changes", browser)
        self.assertEqual(self.store.all()[0]["target"], "window")
        self.fetch.return_value = page("Black headphones")
        self.assertEqual(self.start("tell me when this page changes", browser)["target"], "page")

    def test_misread_letters_are_not_a_change_but_numbers_are(self):
        before = ["Uploading your files to the server", "12 of 80 done"]
        self.assertIsNone(alerts.window_change(before, ["Upl0ading your files to the server", "12 of 80 done"]))
        self.assertEqual(alerts.window_change(before, ["Uploading your files to the server", "13 of 80 done"]), "13 of 80 done")

    def test_shield_pauses_pages_and_blocks_new_ones(self):
        self.fetch.return_value = page("Hello there")
        self.start(f"tell me when {PAGE} changes")
        calls = self.fetch.call_count
        self.shield.return_value = True
        self.assertEqual(self.look()["trouble"], "shield")
        self.assertEqual(self.fetch.call_count, calls)
        with self.assertRaisesRegex(alerts.AlertError, "Shield"):
            self.start(f"tell me when {PAGE} changes")

    def test_do_not_disturb_holds_the_notification(self):
        self.fetch.return_value = page("Hello", price=9)
        self.start(f"tell me when {PAGE} drops below $5")
        self.fetch.return_value, self.quiet = page("Hello", price=4), True
        self.look()
        self.look()
        self.assertEqual(self.told, [])
        self.quiet = False
        self.look()
        self.assertEqual(len(self.told), 1)

    def test_alerts_survive_a_restart_sealed_and_can_be_stopped(self):
        self.fetch.return_value = page("Hello there")
        alert = self.start(f"tell me when {PAGE} changes")
        self.assertNotIn(b"shop.example", (self.dir / "alerts.bin").read_bytes())
        again = alerts.Alerts(self.dir, self.store.hooks)
        self.assertEqual(again.all()[0]["id"], alert["id"])
        self.assertEqual(again.stop(alert["id"])["state"], "stopped")
        self.assertEqual(again.again(alert["id"])["state"], "on")
        self.assertEqual(len(again.all()), 1)
        again.delete(again.all()[0]["id"])
        self.assertEqual(again.all(), [])

    def test_stopping_during_a_look_wins(self):
        self.fetch.return_value = page("Hello", price=9)
        alert = self.start(f"tell me when {PAGE} drops below $5")

        def stop_meanwhile(url):
            self.store.stop(alert["id"])
            return page("Hello", price=1)
        self.fetch.side_effect = stop_meanwhile
        self.assertEqual(self.look()["state"], "stopped")

    def test_an_unreachable_page_is_tried_less_often_and_kept(self):
        self.fetch.return_value = page("Hello there")
        self.start(f"tell me when {PAGE} changes")
        self.fetch.side_effect = alerts.AlertError("I couldn't open that page.")
        for _ in range(9):
            row = self.look()
        self.assertEqual((row["state"], row["trouble"]), ("on", "I couldn't open that page."))
        self.assertGreater(self.store.rows[0]["due"] - alerts.time.time(), 2 * alerts.PAGE_EVERY)

    def test_the_quote_must_be_on_the_page(self):
        reply = json.dumps({"happened": True, "quote": "made up words"})
        self.assertEqual(alerts.judge("it ships", "", ["Order received"], lambda *_: reply), (True, ""))
        for bad in ("yes", "[]", '{"happened": "true"}', ""):
            self.assertEqual(alerts.judge("it ships", "", ["Order received"], lambda *_, r=bad: r), (False, ""))


class Fetching(unittest.TestCase):
    def fetch(self, address, responses):
        import requests

        def reply(status, body=b"", **headers):
            r = requests.Response()
            r.status_code, r.headers = status, requests.structures.CaseInsensitiveDict({"Content-Type": "text/html; charset=utf-8", **headers})
            r._content, r.raw = body, types.SimpleNamespace(close=lambda: None, release_conn=lambda: None)
            r._content_consumed = True
            return r
        with patch.object(alerts.socket, "getaddrinfo", side_effect=lambda host, *a, **k: [(2, 1, 6, "", (address[host], 443))]), \
                patch.object(alerts.shieldpolicy, "require_unprotected"), \
                patch.object(requests.Session, "get", side_effect=[reply(*r[:2], **(r[2] if len(r) > 2 else {})) for r in responses]) as get:
            return alerts.fetch_page("https://shop.example/a"), get

    def test_reads_buttons_and_the_declared_price(self):
        body = b"""<title>Lamp</title><nav>Menu</nav><h1>Desk lamp</h1><button>Sold out</button>
                   <meta property="product:price:amount" content="39.90"><p>A lamp for your desk, in three colors.</p><script>var x='no'</script>"""
        got, _ = self.fetch({"shop.example": "93.184.216.34"}, [(200, body)])
        self.assertEqual((got["title"], got["price"]["value"]), ("Lamp", 39.9))
        self.assertIn("Sold out", got["blocks"])
        self.assertFalse({"Menu", "var x='no'"} & set(got["blocks"]))

    def test_refuses_the_local_network_even_through_a_redirect(self):
        for address in ("127.0.0.1", "192.168.1.1", "169.254.169.254", "::1"):
            with self.subTest(address), self.assertRaisesRegex(alerts.AlertError, "public web pages"):
                self.fetch({"shop.example": address}, [(200, b"")])
        with self.assertRaisesRegex(alerts.AlertError, "public web pages"):
            self.fetch({"shop.example": "93.184.216.34", "router.example": "10.0.0.1"}, [(302, b"", {"Location": "https://router.example/"})])

    def test_says_why_a_page_cannot_be_watched(self):
        for response, why in (((403,), "won't let Capy"), ((404,), "isn't available"), ((200, b"<div id=app></div>"), "in a browser")):
            with self.subTest(why), self.assertRaisesRegex(alerts.AlertError, why):
                self.fetch({"shop.example": "93.184.216.34"}, [(*response, b"")[:2]])


class Routes(unittest.TestCase):
    def setUp(self):
        self.locked = False
        self.app = types.SimpleNamespace(excluded=None, LOCK=types.SimpleNamespace(
            locked=lambda cfg: self.locked, grant_id=lambda cfg: None if self.locked else b"g"))
        self.env = types.SimpleNamespace(cfg={})
        self.sent = types.SimpleNamespace(_json=lambda body, status=200: (status, body))
        self.store = unittest.mock.Mock()
        patcher = patch.object(alerts, "CURRENT", self.store)
        patcher.start()
        self.addCleanup(patcher.stop)

    def post(self, path, body=None):
        return alertroutes.post(self.sent, types.SimpleNamespace(path=path), body or {}, self.env, self.app)

    def test_everything_is_locked_and_the_notice_says_nothing(self):
        self.locked = True
        self.assertEqual(alertroutes.get(self.sent, types.SimpleNamespace(path="/api/alerts"), self.env, self.app)[0], 423)
        self.assertEqual(self.post("/api/alerts/create", {"url": "example.com"})[0], 423)
        self.assertEqual(self.post("/api/alerts/notice"), (200, {"text": None}))
        self.assertIn("Unlock", alertroutes.from_chat("tell me when this page changes", self.env, self.app)["reply"])
        self.store.start.assert_not_called()

    def test_chat_starts_an_alert_and_leaves_other_messages_alone(self):
        self.assertIsNone(alertroutes.from_chat("what's the weather", self.env, self.app))
        self.store.start.return_value = {"label": "Shop", "when": "it changes", "target": "page", "price": ""}
        got = alertroutes.from_chat("tell me when https://example.com changes", self.env, self.app)
        self.assertIn("I'll watch “Shop” and tell you when it changes", got["reply"])
        self.store.start.side_effect = alerts.AlertError("I can't find a price there.")
        self.assertEqual(alertroutes.from_chat("tell me when https://example.com changes", self.env, self.app), {"reply": "I can't find a price there."})

    def test_the_page_can_add_an_address_without_https(self):
        self.store.watch_page.return_value = {"id": "a" * 12}
        self.assertEqual(self.post("/api/alerts/create", {"url": "example.com/x", "when": ""})[0], 200)
        self.assertEqual(self.store.watch_page.call_args[0][0], "https://example.com/x")
        self.store.stop.side_effect = KeyError("x")
        self.assertEqual(self.post(f"/api/alerts/{'a' * 12}/stop")[0], 404)


if __name__ == "__main__":
    unittest.main()
