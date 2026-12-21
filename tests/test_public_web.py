"""Public answers with Shield on. Providers and socket responses are synthetic."""
import http.client
import importlib.util
import os
from pathlib import Path
import socket
import ssl
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch


APP = Path(__file__).resolve().parents[1] / "app"


class PublicWebTests(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=root, USERPROFILE=root, MYRECALL_ROOT=root))
        self.enterContext(patch.object(sys, "path", [str(APP), *sys.path]))
        import publicweb
        import shieldpolicy
        self.pw = publicweb
        self.enterContext(patch.object(shieldpolicy, "_STATE_PATH", Path(root) / "policy.json"))
        shieldpolicy.install()
        spec = importlib.util.spec_from_file_location("fixture_optin_web", APP / "websearch.py")
        w = self.web = importlib.util.module_from_spec(spec)
        self.enterContext(patch.dict(sys.modules, fixture_optin_web=w))
        spec.loader.exec_module(w)
        self.addCleanup(w.STORE.c.close)
        self.addCleanup(w.POOL.shutdown)
        self.enterContext(patch.object(w, "spec", return_value={}))
        self.enterContext(patch.object(w._S, "get", side_effect=AssertionError("Unprotected network")))
        self.enterContext(patch.object(w, "personalize", side_effect=AssertionError("Personal context")))
        self.cfg = {"shield_web": True, "web_home_city": "Private", "web_brave_key": "private"}
        self.status_url = "https://www.githubstatus.com/api/v2/status.json"

    def lookup(self, q, **kwargs):
        return self.web.grounded_lookup(self.web.resolve_request(q), self.cfg, **kwargs)

    def test_strict_permission_and_automatic_switch(self):
        with patch.object(self.web, "fetch") as get:
            for v in (False, None, "true", 1):
                self.cfg["shield_web"] = v
                self.assertEqual(self.lookup("Is GitHub down?")["outcome"], "source_disabled")
            self.cfg.update(shield_web=True, web_auto=False)
            self.assertEqual(self.lookup("Is GitHub down?")["outcome"], "source_disabled")
            get.assert_not_called()
            get.return_value = {"status": {"indicator": "none", "description": "All Systems Operational"}}
            answer = self.lookup("Search the web for Is GitHub down?")
            self.assertIn("All Systems Operational", answer["answer"])
            self.assertEqual(answer["sources"][0]["site"], "GitHub Status")
            self.assertTrue(answer["freshness"])
            get.assert_called_once_with(self.status_url)
        self.assertTrue(self.web.shieldpolicy.enabled())
        self.assertFalse(self.pw.active())

    def test_private_creative_and_attached_requests_never_search(self):
        with patch.object(self.web, "fetch", side_effect=AssertionError("Private query")) as get:
            for q in ("Search the web for my last invoice", "Look up 127.0.0.1", "Google name@example.org",
                      "Search the web for this window", "Search the web for /Users/test/Notes",
                      "Look up the latest messages", "Look up password: sample"):
                self.assertEqual(self.lookup(q)["outcome"], "privacy_refusal", q)
            for q in ("Write a poem about snow tomorrow", "Explain photosynthesis", "Draft an email about today's outage",
                      "What did I see on my screen yesterday?", "Why is my internet down?", "Review this attachment today"):
                self.assertIsNone(self.lookup(q), q)
            request = self.web.resolve_request("What time is it in Tokyo?", scope="private")
            self.assertIsNone(self.web.grounded_lookup(request, self.cfg, explicit=True))
            self.assertIn("Which city", self.lookup("Weather today?")["need"])
            get.assert_not_called()

    def test_world_clock_uses_public_timezone(self):
        with patch.object(self.web, "fetch", return_value={"results": [
                {"name": "Tokyo", "country": "Japan", "latitude": 35.68, "longitude": 139.69, "timezone": "Asia/Tokyo"}]}) as get:
            answer = self.lookup("What time is it in Tokyo?")
            self.assertIn("Tokyo", answer["answer"])
            self.assertEqual(answer["sources"][0]["site"], "Open-Meteo")
            self.assertEqual(get.call_args.args[1]["name"], "Tokyo")

    def test_explicit_how_to_keeps_private_qualifiers_local(self):
        self.assertEqual(self.pw.terms("Search the web for how can I change Safari settings?"),
                         "how to change Safari settings?")
        self.assertTrue(self.pw.private("Search the web for how can I change my bank account?"))
        self.assertTrue(self.pw.private("Look up how do I share this file?"))
        self.assertFalse(self.pw.private("Search the web for how can I change Safari settings?"))

    def test_evidence_and_no_following_links(self):
        seen = []
        def provider(url, params, *args, **kwargs):
            self.assertTrue(self.pw.active())
            seen.append((url, params))
            if "bing.com" in url:
                return ('<li class="b_algo"><h2><a href="https://example.org/moon">Moon phases</a></h2>'
                        '<p>Moon phases change throughout the lunar month.</p></li>')
            return {} if "wikipedia" in url else ""
        with patch.object(self.web, "fetch", side_effect=provider):
            answer = self.lookup("Search the web for Moon phases")
        self.assertEqual(answer["outcome"], "synthesis")
        self.assertEqual(answer["sources"][0]["url"], "https://example.org/moon")
        self.assertIn("lunar month", answer["context"])
        self.assertNotIn("example.org", str(seen))
        self.assertNotIn("private", str(seen).lower())
        self.assertIn("Moon phases", str(seen))
        self.assertFalse(self.web.POOL.submit(self.pw.active).result())

    def test_failed_and_invalid_searches_do_not_guess(self):
        with patch.object(self.web, "fetch", return_value=""):
            for q in ("What is the latest version of macOS?", "Is Cloudflare down?", "Today's US news"):
                result = self.lookup(q)
                self.assertTrue(result["need"], q)
                self.assertFalse(result.get("freshness"))
                self.assertFalse(result.get("answer"))

    def test_locked_can_revoke_but_not_grant(self):
        import controlroutes
        app = Mock(SENSITIVE_PREFS=(), MASK="masked")
        app.LOCK.locked.return_value = True
        handler, route = Mock(), Mock(path="/api/prefs/all")
        env = Mock(cfg={})
        controlroutes.post(handler, None, route, {"shield_web": True}, env, app)
        self.assertEqual(handler._json.call_args.args[1], 423)
        app.set_prefs.assert_not_called()
        env.cfg["shield_web"] = True
        controlroutes.post(handler, None, route, {"shield_web": False}, env, app)
        app.set_prefs.assert_called_once_with(env.cfg, {"shield_web": False})

    def test_transport_scope(self):
        with self.assertRaises(PermissionError):
            self.web.fetch(self.status_url)
        with self.pw.authorized(self.cfg):
            for url in ("https://example.org", self.status_url + "?extra=1", "https://www.bing.com/other",
                        "http://www.bing.com/search", "https://127.0.0.1/search", "https://bob@www.bing.com/search"):
                with self.assertRaises(PermissionError):
                    self.web.fetch(url)
            with self.assertRaises(PermissionError):
                self.web.shieldpolicy.require_unprotected()
        with self.assertRaises(PermissionError), self.pw.authorized(self.cfg):
            self.cfg["shield_web"] = False
            self.web.fetch(self.status_url)

    def test_fixed_https_request_and_no_redirects(self):
        raw = Mock()
        target = ("8.8.8.8", 443)
        raw.getpeername.return_value = target
        def resolve(name, port, **kwargs):
            sys.audit("socket.getaddrinfo", name, port, 0, 1, 6)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", target)]
        raw.connect.side_effect = lambda addr: sys.audit("socket.connect", raw, addr)
        response = MagicMock()
        response.__enter__.return_value = response
        response.status = 200
        response.read.return_value = b'{"status":{"indicator":"minor","description":"Minor outage"}}'
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        with patch.object(socket, "getaddrinfo", side_effect=resolve), patch.object(socket, "socket", return_value=raw), \
             patch.object(ssl, "create_default_context", return_value=ctx), patch.object(ctx, "wrap_socket", return_value=raw), \
             patch.object(http.client.HTTPSConnection, "getresponse", return_value=response):
            self.assertIn("Minor outage", self.lookup("Is GitHub down right now?")["answer"])
            raw.connect.assert_called_once_with(target)
            payload = raw.sendall.call_args.args[0]
            self.assertTrue(payload.startswith(b"GET /api/v2/status.json HTTP/1.1\r\nHost: www.githubstatus.com\r\n"))
            self.assertNotIn(b"Cookie:", payload)
            self.assertNotIn(b"Authorization:", payload)
            response.status = 302
            self.assertTrue(self.lookup("Is GitHub down?")["need"])
            self.assertEqual(raw.sendall.call_count, 2)

    def test_local_calendar_clock_and_tip(self):
        from datetime import datetime, timezone
        import capyguide
        now = datetime(2026, 12, 21, 7, 5, tzinfo=timezone.utc)
        questions = {
            "What day is it today?": "Monday, December 21, 2026",
            "What's today's date?": "December 21",
            "What time is it?": "7:05 AM UTC",
            "How many days until Christmas?": "4 days until Friday, December 25",
            "Days until January 1st?": "11 days",
            "How many days until December 21?": "today",
            "What is a 20% tip on $83.75 and the total?": "$100.50",
            "15% tip on $10.10": "$1.52",
        }
        for q, expected in questions.items():
            self.assertIn(expected, capyguide.everyday(q, now), q)
        for q in ("What time is it in Paris?", "How long until my meeting?", "Today's sports scores",
                  "What time is the game today?", "Days until February 31?", "Explain a 15% tip on a bill"):
            self.assertFalse(capyguide.everyday(q, now), q)

    def test_apple_release_text_only_and_no_duplicate_clock(self):
        with patch.object(self.web, "fetch", return_value="<p>The latest version of macOS is <strong>99.2.1</strong>.</p>") as fetch:
            answer = self.lookup("What is the latest version of macOS?")
            self.assertIn("macOS 99.2.1", answer["answer"])
            self.assertEqual(answer["sources"][0]["site"], "Apple Support")
            fetch.assert_called_once_with("https://support.apple.com/en-us/100100", as_json=False)
        with patch.object(self.web, "fetch", return_value="macOS 15.0 security update 2024"):
            self.assertEqual(self.lookup("Latest macOS version")["outcome"], "absent_evidence")
        with patch.object(self.web, "geocode", return_value=dict(name="Tokyo", region="Tokyo", country="JP", timezone="Asia/Tokyo")):
            self.assertEqual(self.lookup("What time is it in Tokyo right now?")["answer"].count("Tokyo"), 1)

    def test_verified_opponent_for_named_team_and_pronoun(self):
        from datetime import datetime, timedelta, timezone
        team = dict(id="8", name="Northern Blues", league="nhl")
        game = dict(id="game", league="nhl", state="pre", home={"id": "9", "name": "Southern Stars"},
                    away=team, date=(datetime.now(timezone.utc) + timedelta(days=3)).isoformat())
        w = self.web
        with patch.object(w, "find_teams", return_value=[[team]]), \
             patch.object(w, "sports_intent", return_value={"name": "next"}), \
             patch.object(w, "team_games", return_value={"next": game}) as schedules, \
             patch.object(w, "fetch", side_effect=AssertionError("unexpected extra request")):
            first = self.lookup("When do the Northern Blues play next?")
            self.assertIn("Southern Stars", first["answer"])
            req = w.resolve_request("Who do they play next?", first["turn"])
            self.assertEqual(req.query, "Who do they play next?")
            second = w.grounded_lookup(req, self.cfg)
            self.assertEqual(second["answer"], first["answer"])
            self.assertEqual(second["sources"][0]["site"], "ESPN")
            self.assertTrue(second["freshness"])
            self.assertEqual(schedules.call_count, 2)
            self.assertEqual(self.lookup("Who do they play next?")["outcome"], "ambiguous_identity")
            self.assertIn("need", w.scheduled_game("Are they playing tonight?", team, {"next": game}))
            for bad in (dict(game, state="post"), dict(game, detail="Postponed"), dict(game, away={"id": "10"}),
                        dict(game, date="2020-01-01T12:00:00Z"), dict(game, league="nba")):
                self.assertIn("need", w.scheduled_game("Next game?", team, {"next": bad}))
            self.cfg["shield_web"] = False
            self.assertEqual(w.grounded_lookup(req, self.cfg)["outcome"], "source_disabled")
            self.assertEqual(schedules.call_count, 2)

    def test_restaurant_location_filter_and_hours_followup(self):
        import dining
        guide = """
        <h2>Eat</h2><h3>The Hill</h3>
        <li><bdi><span class="fn org listing-name"><a>Example Trattoria</a></span>,
        <span class="adr listing-address street-address">100 Test Ave</span>
        <span class="note listing-hours">Mon-Sun 7am-10pm</span> Italian food.</bdi></li>
        <li><span class="listing-name">Noon</span><span class="listing-address">110 Test St</span>Italian. Lunch only.</li>
        <h3>Elsewhere</h3><li><span class="listing-name">Outside</span>
        <span class="listing-address">20 Test Ave</span>Italian.</li><h2>Sleep</h2>"""
        bad = {"title": "Wrong place", "url": "https://example.org/other",
               "snippet": "Italian restaurants in Burkburnett, TX at 240 Sample Avenue."}
        correct = {"title": "Example Trattoria | Hours", "url": "https://example.org/hours",
                   "snippet": "100 Test Ave, St. Louis. Monday - Tuesday: Closed. Wednesday: 11am - 9pm."}
        q = "Recommend three Italian restaurants on The Hill in St. Louis for dinner."
        self.assertEqual(dining.request("Restaurants in St Louis, MO")["city"], "St. Louis, MO")
        self.assertEqual(dining.request("Italian restaurants The Hill St Louis")["area"], "The Hill")
        w = self.web
        with patch.object(w, "bing", return_value=[bad]) as bing, patch.object(self.pw, "_duck", return_value=[]), \
             patch.object(w, "fetch", return_value={"parse": {"title": "St. Louis", "text": guide}}):
            info = self.lookup(q)
            self.assertIn("Example Trattoria", info["answer"])
            for wrong in ("Noon", "Outside", "Wrong place", "7am"):
                self.assertNotIn(wrong, info["answer"])
            req = w.resolve_request("Which of those are open on Monday?", info["turn"])
            self.assertEqual(w.grounded_lookup(req, self.cfg)["outcome"], "absent_evidence")
            bing.return_value = [correct]
            hours = w.grounded_lookup(req, self.cfg)
            self.assertIn("Closed", hours["answer"])
            self.assertNotIn("7am", hours["answer"])
            self.assertEqual(hours["sources"][0]["url"], correct["url"])
            self.assertEqual(hours["turn"], info["turn"])
            self.assertEqual(w.resolve_request(req.query, "not-a-real-turn").prior, {})

    def test_dining_no_inferred_location_or_private_requests(self):
        import capyguide
        with patch.object(self.web, "fetch", side_effect=AssertionError("No network")):
            self.assertIn("Which city", self.lookup("Where can I get pizza near me?")["need"])
            self.assertIn("Which city", capyguide.local_answer("Recommend a restaurant", {}))
            self.assertIn("Temporary chat", capyguide.local_answer("Pizza in Chicago", {}, temporary=True))
            self.assertTrue(self.lookup("Recommend restaurants near 15 Example Street")["need"])
            self.assertTrue(self.lookup("Restaurants in Chicago with my client", explicit=True)["need"])
            self.cfg["shield_web"] = False
            self.assertEqual(self.lookup("Best sushi in Chicago?")["outcome"], "source_disabled")
