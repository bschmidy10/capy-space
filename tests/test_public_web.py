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
        import shieldredaction  # noqa: F401 - loaded before sys.modules is patched, because numpy loads only once
        self.pw = publicweb
        self.enterContext(patch.object(shieldpolicy, "_STATE_PATH", Path(root) / "policy.json"))
        shieldpolicy.install()
        spec = importlib.util.spec_from_file_location("fixture_optin_web", APP / "websearch.py")
        w = self.web = importlib.util.module_from_spec(spec)
        self.enterContext(patch.dict(sys.modules, fixture_optin_web=w))
        spec.loader.exec_module(w)
        self.addCleanup(w.STORE.c.close)
        self.addCleanup(w.POOL.shutdown)
        self.enterContext(patch.object(w._S, "get", side_effect=AssertionError("Unprotected network")))
        self.enterContext(patch.object(w, "personalize", side_effect=AssertionError("Personal context")))
        self.cfg = {"web_home_city": "Private", "web_brave_key": "private"}
        self.status_url = "https://www.githubstatus.com/api/v2/status.json"

    def lookup(self, q, **kwargs):
        return self.web.grounded_lookup(self.web.resolve_request(q), self.cfg, **kwargs)

    def test_searches_with_shield_on_and_follows_the_one_switch(self):
        with patch.object(self.web, "fetch") as get:
            get.return_value = {"status": {"indicator": "none", "description": "All Systems Operational"}}
            self.assertIn("All Systems Operational", self.lookup("Is GitHub down?")["answer"])
            get.reset_mock()
            self.cfg["web_auto"] = False
            self.assertEqual(self.lookup("Is GitHub down?")["outcome"], "source_disabled")
            get.assert_not_called()
            answer = self.lookup("Search the web for Is GitHub down?")
            self.assertIn("All Systems Operational", answer["answer"])
            self.assertEqual(answer["sources"][0]["site"], "GitHub Status")
            self.assertTrue(answer["freshness"])
            get.assert_called_once_with(self.status_url)
        self.assertTrue(self.web.shieldpolicy.enabled())
        self.assertFalse(self.pw.active())

    def test_your_own_things_and_bare_details_never_search(self):
        with patch.object(self.web, "fetch", side_effect=AssertionError("Private query")) as get:
            for q in ("Search the web for my last invoice", "Look up what's in my inbox", "Look up 127.0.0.1",
                      "Google name@example.org", "Search the web for this window", "Search the web for /Users/test/Notes",
                      "Look up 214-555-0100", "Look up how do I share this file?"):
                self.assertEqual(self.lookup(q)["outcome"], "privacy_refusal", q)
            with self.assertRaises(self.web.PrivacyError):
                self.lookup("Look up password: sample")
            for q in ("Write a poem about snow tomorrow", "Explain photosynthesis", "Draft an email about today's outage",
                      "What did I see on my screen yesterday?", "Why is my internet down?", "Review this attachment today",
                      "The client is cancelling today's meeting", "What stock did I buy yesterday?"):
                self.assertIsNone(self.lookup(q), q)
            request = self.web.resolve_request("What time is it in Tokyo?", scope="private")
            self.assertIsNone(self.web.grounded_lookup(request, self.cfg, explicit=True))
            self.assertIn("Which city", self.lookup("Weather today?")["need"])
            get.assert_not_called()

    def _sent(self, q, names=(), hide=()):
        """Everything a lookup would send to a provider."""
        import shieldlabels
        sent = []
        def provider(url, params=None, *args, **kwargs):
            sent.append(str(params or ""))
            return "" if "wikipedia" not in url and "wikidata" not in url else {}
        with patch.object(self.web, "fetch", side_effect=provider), \
             patch.object(self.pw.webprivacy, "NAMES", lambda: list(names)), \
             patch.object(shieldlabels, "always_hide", return_value=list(hide)):
            info = self.lookup(q)
        return " ".join(sent), info

    def test_private_details_are_removed_and_the_rest_is_searched(self):
        names, hide = ["Sarah Chen", "Austin"], ["Project Bluebird"]
        for q, gone, kept in (
                ("Search the web for flight delays, my phone is 214-555-0100", "0100", "flight delays"),
                ("Search the web for plumbers who take someone@example.org", "example.org", "plumbers"),
                ("What time does the Apple store at 4512 Oak Lawn Avenue close?", "Oak Lawn", "Apple store"),
                ("Search the web for the Acme press release by sarah chen", "chen", "Acme press release"),
                ("Search the web for suppliers for project bluebird", "bluebird", "suppliers"),
                ("Search the web for museum hours, my name is Alex Doe", "Doe", "museum hours"),
                ("Search the web for parcel 940011189922385744 delivery times", "9400", "delivery times"),
                ("Search the web for printer error on nas.local", "nas.local", "printer error")):
            sent, info = self._sent(q, names, hide)
            self.assertIn(kept.lower(), sent.lower(), q)
            self.assertNotIn(gone.lower(), sent.lower(), q)
            self.assertIn("private detail", info["note"], q)
        for q in ("Best tacos in Austin", "What time does 5 Guys close?", "Things to do on 6th street in Austin this weekend"):
            sent, info = self._sent(q, names, hide)
            self.assertTrue(sent, q)
            self.assertNotIn("note", info, q)

    def test_nothing_is_sent_when_the_hide_list_cannot_be_read(self):
        import shieldlabels
        with patch.object(self.web, "fetch") as get, patch.object(shieldlabels, "always_hide", side_effect=ValueError("locked")):
            self.assertEqual(self.lookup("Is GitHub down?")["outcome"], "privacy_refusal")
            get.assert_not_called()

    def test_same_questions_are_searched_with_shield_on_and_off(self):
        w, questions = self.web, (
            "What is the population of Texas?", "Who is the CEO of Nvidia?", "How much is a Tesla Model 3?",
            "When does Costco open on Sunday?", "Who won the Cowboys game last night?", "iPhone 17 Pro specs",
            "What did the latest Fed meeting decide?", "Best tacos in Dallas", "Explain photosynthesis", "Will I be late today?")
        on = [bool(self.pw.public_kind(q, w)) for q in questions]
        with patch.object(w.shieldpolicy, "enabled", return_value=False), patch.object(w, "personalize", side_effect=lambda q, prefs=None: q):
            off = [bool(w.classify(q)) for q in questions]
        self.assertEqual(on, off)
        self.assertEqual(on, [True] * 8 + [False] * 2)

    def test_agent_searches_and_reads_only_what_a_search_found(self):
        w, page = self.web, {"title": "Hours", "text": "Open daily"}
        found = "https://example.org/hours?store=7"
        with patch.object(self.pw, "snippets", return_value={"sources": [{"title": "Hours", "url": found}], "context": "Open", "read": 1}) as search:
            self.assertIn(found, w.agent_search("store hours for sarah@example.org", self.cfg))
            self.assertNotIn("sarah", str(search.call_args))
        with patch.object(self.pw, "open_page", return_value=page) as opened:
            self.assertIn("Open daily", w.agent_read(found))
            self.assertIn("Open daily", w.agent_read("https://example.org/about"))
            opened.reset_mock()
            for url in ("https://example.org/?note=private+words", "https://example.org/sarah@example.org", "http://example.org/",
                        "https://192.168.1.1/", "https://example.org/214-555-0100"):
                self.assertIn("Shield", w.agent_read(url), url)
            opened.assert_not_called()

    GEO = {"name": "Dallas", "admin1": "Texas", "country": "United States", "country_code": "US",
           "latitude": 32.78, "longitude": -96.8, "timezone": "America/Chicago"}

    def _searched(self):
        """Ordinary web search, recording the questions it gets."""
        asked = []
        def search(web, q, deep, more=(), look_for="", days=(), today=None):
            asked.append(q)
            return {"sources": [{"n": 1, "site": "example.org", "title": "Weather", "url": "https://example.org/"}],
                    "context": "[1] Sunny", "read": 1}
        return asked, patch.object(self.pw, "snippets", side_effect=search)

    def test_reply_to_which_city_searches_the_weather_question(self):
        asked, search = self._searched()
        with search, patch.object(self.web, "fetch", side_effect=AssertionError("single-topic source")):
            for reply, place in (("Dallas", "Dallas"), ("dallas", "Dallas"), ("Dallas, TX", "Dallas, TX"), ("in Dallas", "Dallas"),
                                 ("I'm in Dallas, Texas", "Dallas, Texas"), ("75201", "75201")):
                first = self.lookup("what's the weather?")
                self.assertIn("Which city", first["need"])
                self.assertTrue(self.web.public_followup(reply, first["turn"]))
                answer = self.web.grounded_lookup(self.web.resolve_request(reply, first["turn"]), self.cfg)
                self.assertEqual(asked.pop(), f"{place.replace(',', '')} weather today")
                self.assertEqual((answer["outcome"], answer["cards"]), ("synthesis", []))

    def test_reply_keeps_the_day_and_a_follow_up_keeps_the_city(self):
        asked, search = self._searched()
        with search:
            first = self.lookup("is it going to rain tomorrow?")
            self.web.grounded_lookup(self.web.resolve_request("Dallas", first["turn"]), self.cfg)
            self.assertEqual(asked.pop(), "Dallas weather tomorrow")
            first = self.lookup("weather in Dallas today")
            self.web.grounded_lookup(self.web.resolve_request("and tomorrow?", first["turn"]), self.cfg)
            self.assertEqual(asked.pop(), "Dallas weather tomorrow")

    def test_prices_are_ordinary_searches(self):
        asked, search = self._searched()
        with search, patch.object(self.web, "fetch", side_effect=AssertionError("single-topic source")):
            for q in ("Nvidia stock price", "bitcoin price today", "100 usd to eur", "how is the stock market doing"):
                self.assertEqual(self.lookup(q)["kind"], "web", q)
                self.assertEqual(asked[0], q)
                asked.clear()

    def test_other_replies_to_which_city_are_not_sent_as_a_place(self):
        with patch.object(self.web, "fetch", side_effect=AssertionError("Not a place")):
            turn = self.lookup("weather today")["turn"]
            for reply in ("never mind", "thanks", "no", "here", "why do you need that?", "write me a poem", "what can you do",
                          "tell me about yourself"):
                self.assertFalse(self.web.public_followup(reply, turn), reply)
                self.assertEqual(self.web.resolve_request(reply, turn).query, reply)
            self.assertFalse(self.web.public_followup("Dallas"))  # only as a reply

    def test_places_named_beside_the_word_weather(self):
        place = self.web.weather_place
        for q in ("weather dallas", "Dallas weather", "dallas weather tomorrow", "what's the dallas forecast", "forecast Dallas this weekend",
                  "what's the weather in dallas right now", "how's the weather in Dallas", "Dallas weather right now?"):
            self.assertEqual(place(q), "Dallas", q)
        self.assertEqual(place("new york weather"), "New York")
        for q in ("what's the weather", "weather", "weather like today", "how's the weather looking", "weather radar", "hourly weather",
                  "is the weather nice", "weather this week", "will it be cold tomorrow", "current temperature",
                  "what will the weather be like tomorrow", "weather report please", "tell me the weather"):
            self.assertIsNone(place(q), q)

    def test_region_without_a_comma(self):
        fetch = lambda url, params=None, **_: {"results": [self.GEO] if params["name"].lower() == "dallas" else []}  # noqa: E731
        with patch.object(self.web, "fetch", side_effect=fetch):
            for name in ("dallas tx", "Dallas Texas"):
                self.assertEqual(self.web.geocode(name)["name"], "Dallas", name)
            self.assertIsNone(self.web.geocode("Dallas Maine"))

    def test_hours_and_places_to_go_search_the_web(self):
        kind = lambda q: self.pw.public_kind(q, self.web)  # noqa: E731
        for q in ("what time does costco close", "best pizza in dallas", "is Target open on New Year's Day", "best things to do in Austin",
                  "when does the DMV open", "good coffee shops near Union Station"):
            self.assertEqual(kind(q), "web", q)
        for q in ("best pizza near me", "how do I make good pizza in the oven", "best way to write a loop in python",
                  "what time does my meeting close", "how do I open a jar"):
            self.assertIsNone(kind(q), q)

    def test_questions_are_searched_in_the_words_pages_use(self):
        for q, words in (("who won the cowboys game", "cowboys game final score"),
                         ("did the Cowboys win last night?", "Cowboys game final score last night"),
                         ("when do the chiefs play next", "chiefs schedule next game"),
                         ("what time does costco close", "costco hours"),
                         ("when does Target open on New Year's Day?", "Target hours on New Year's Day"),
                         ("what time does the dmv close in dallas", "dmv hours in dallas"),
                         ("how much is a tesla model 3?", "tesla model 3 price"),
                         ("who is the president of france", "president of france"),
                         ("explain photosynthesis", "explain photosynthesis")):
            self.assertEqual(self.pw.engine_terms(q), words)

    def test_score_headlines_count_as_evidence(self):
        ok = self.web.relevant
        self.assertTrue(ok({"title": "Cowboys beat Giants 24-17", "snippet": ""}, "did the cowboys win last night"))
        self.assertFalse(ok({"title": "Lakers beat Suns", "snippet": ""}, "did the cowboys win last night"))
        self.assertTrue(ok({"title": "Last night's results", "snippet": ""}, "last night"))

    def test_world_clock_uses_public_timezone(self):
        with patch.object(self.web, "fetch", return_value={"results": [
                {"name": "Tokyo", "country": "Japan", "latitude": 35.68, "longitude": 139.69, "timezone": "Asia/Tokyo"}]}) as get:
            answer = self.lookup("What time is it in Tokyo?")
            self.assertIn("Tokyo", answer["answer"])
            self.assertEqual(answer["sources"][0]["site"], "Open-Meteo")
            self.assertEqual(get.call_args.args[1]["name"], "Tokyo")

    def test_explicit_how_to_terms(self):
        self.assertEqual(self.pw.terms("Search the web for how can I change Safari settings?"),
                         "how to change Safari settings?")
        self.assertFalse(self.pw.private("Search the web for how can I change my bank account?"))
        self.assertTrue(self.pw.private("Look up how do I share this file?"))
        self.assertFalse(self.pw.private("Search the web for how can I change Safari settings?"))

    def test_evidence_and_no_following_links(self):
        seen = []
        self.enterContext(patch.object(self.pw, "open_page", return_value=None))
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
            self.cfg["web_auto"] = False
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

    def _page_server(self, replies, address="8.8.8.8"):
        """Sockets that answer each request with the next (status, headers, body). Returns (hosts looked up, socket)."""
        raw, hosts = Mock(), []
        raw.getpeername.return_value = (address, 443)
        raw.connect.side_effect = lambda addr: sys.audit("socket.connect", raw, addr)
        def resolve(name, port, **kwargs):
            sys.audit("socket.getaddrinfo", name, port, 0, 1, 6)
            hosts.append(name)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 443))]
        def respond():
            status, headers, body = replies.pop(0)
            response = MagicMock(status=status)
            response.__enter__.return_value = response
            response.getheader.side_effect = headers.get
            response.read1.side_effect = [body, b""]
            return response
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        for p in (patch.object(socket, "getaddrinfo", side_effect=resolve), patch.object(socket, "socket", return_value=raw),
                  patch.object(ssl, "create_default_context", return_value=ctx), patch.object(ctx, "wrap_socket", return_value=raw),
                  patch.object(http.client.HTTPSConnection, "getresponse", side_effect=respond)):
            self.enterContext(p)
        return hosts, raw

    HOURS = (b"<title>Hours</title><nav>Menu 1</nav><p>Our warehouses keep the same opening hours across the country, "
             b"except on public holidays such as New Year's Day.</p><table><tr><td>Sunday</td><td>10 AM - 6 PM</td></tr></table>"
             b"<p>Members can also shop online at any time and collect an order from a warehouse nearby.</p>")

    def _open(self, url, listed=True):
        with self.pw.authorized(self.cfg):
            if listed:
                self.pw._active.get().pages.add(url)
            return self.pw.open_page(self.web, url)

    def test_result_page_is_read_without_cookies(self):
        hosts, raw = self._page_server([(200, {"Content-Type": "text/html"}, self.HOURS)])
        page = self._open("https://example.org/hours?store=1")
        self.assertIn("Sunday | 10 AM - 6 PM", page["text"])
        self.assertNotIn("Menu", page["text"])
        payload = raw.sendall.call_args.args[0]
        self.assertTrue(payload.startswith(b"GET /hours?store=1 HTTP/1.1\r\nHost: example.org\r\n"))
        for header in (b"Cookie:", b"Authorization:", b"Referer:"):
            self.assertNotIn(header, payload)
        self.assertIsNone(self.web.STORE.page("https://example.org/hours?store=1", 60))  # nothing kept on disk

    def test_only_listed_public_pages_open(self):
        hosts, raw = self._page_server([])
        with self.assertRaises(PermissionError):
            self._open("https://example.org/", listed=False)
        with self.assertRaises(PermissionError):
            self.pw.open_page(self.web, "https://example.org/")  # outside a lookup
        for url in ("http://example.org/", "https://127.0.0.1/", "https://[::1]/", "https://localhost/", "https://nas.local/",
                    "https://router.lan/", "https://bob@example.org/", "https://example.org:8443/", "file:///etc/hosts"):
            self.assertIsNone(self._open(url), url)
        self.assertEqual(hosts, [])
        raw.sendall.assert_not_called()

    def test_page_on_a_private_address_is_refused(self):
        _, raw = self._page_server([(200, {"Content-Type": "text/html"}, self.HOURS)], address="192.168.1.1")
        with self.assertRaises(PermissionError):
            self._open("https://example.org/")
        raw.sendall.assert_not_called()

    def test_page_redirects_stay_on_the_site(self):
        hosts, _ = self._page_server([(301, {"Location": "https://www.example.org/hours"}, b""),
                                      (200, {"Content-Type": "text/html"}, self.HOURS)])
        self.assertTrue(self._open("https://example.org/hours"))
        self.assertEqual(hosts, ["example.org", "www.example.org"])
        for place in ("https://elsewhere.example.com/", "http://example.org/", "https://192.168.1.1/"):
            hosts, _ = self._page_server([(302, {"Location": place}, b"")])
            self.assertIsNone(self._open("https://example.org/hours"), place)
            self.assertEqual(hosts, ["example.org"])

    def test_page_stops_when_the_globe_is_turned_off(self):
        _, raw = self._page_server([(200, {"Content-Type": "text/html"}, self.HOURS)])
        with self.assertRaises(PermissionError), self.pw.authorized(self.cfg):
            self.pw._active.get().pages.add("https://example.org/")
            self.cfg["web_auto"] = False
            self.pw.open_page(self.web, "https://example.org/")
        raw.sendall.assert_not_called()

    def test_answer_uses_the_page_when_the_preview_lacks_it(self):
        bing = "".join(f'<li class="b_algo"><h2><a href="https://site{n}.example.org/">Costco hours {n}</a></h2>'
                       '<p>Check Costco hours for a warehouse.</p></li>' for n in range(5))
        with patch.object(self.web, "fetch", side_effect=lambda url, *a, **k: bing if "bing.com" in url else ""), \
             patch.object(self.pw, "open_page", side_effect=lambda web, url, t: web.page_text(url, self.HOURS.decode())) as opened:
            answer = self.lookup("what time does costco close on Sunday")
        self.assertIn("Sunday | 10 AM - 6 PM", answer["context"])
        self.assertEqual(opened.call_count, 5)
        self.assertEqual(answer["read"], 5)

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

    def test_scores_and_restaurants_are_ordinary_web_searches(self):
        w = self.web
        questions = ("Did the Celtics win last night?", "When do the Northern Blues play next?", "Restaurants in St. Louis",
                     "What are the best places to eat in Chicago?")
        for q in questions:
            self.assertEqual(self.pw.public_kind(q, w), "web", q)
            with patch.object(w, "personalize", side_effect=lambda q, prefs=None: q):
                self.assertEqual(w.classify(q), "web", q)
        for q in ("Where can I get pizza near me?", "Restaurants in Chicago with my client"):
            self.assertIsNone(self.pw.public_kind(q, w), q)
        with patch.object(w, "fetch", return_value="") as fetch:
            self.assertTrue(self.lookup(questions[0])["need"])
        self.assertFalse([c.args[0] for c in fetch.call_args_list if "espn" in c.args[0]])


if __name__ == "__main__":
    unittest.main()
