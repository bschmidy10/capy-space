"""Sports subscriptions, scheduler and wire regressions. All data and endpoints are fixtures."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
import http.client
import io
import json
import os
from pathlib import Path
import socket
import ssl
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import scorefeed as feed
import shieldpolicy as shield


def event(day, state="in", records=("5-2", "4-3"), scores=("20", "17"), gid="99", status_name=None,
          period=3, start=None):
    start = start or datetime.combine(day, datetime.min.time(), timezone.utc) + timedelta(hours=18)
    teams = []
    for i, (side, name) in enumerate((("home", "Hawks"), ("away", "Bears"))):
        teams.append({"homeAway": side, "team": {"id": str(i + 1), "displayName": "Fixture " + name,
                      "shortDisplayName": name, "abbreviation": name[0], "links": ["https://ignored.invalid"]},
                      "score": scores[i], "records": ([{"type": "total", "summary": records[i]}] if records[i] else [])
                      + [{"type": "home", "name": "home", "summary": "88-88"}]})
    status = {"period": period, "type": {"state": state, "completed": state == "post",
              "name": status_name or {"pre": "STATUS_SCHEDULED", "in": "STATUS_IN_PROGRESS", "post": "STATUS_FINAL"}[state],
              "shortDetail": "Final/OT" if period == 4 else state}}
    return {"id": gid, "date": start.isoformat(), "competitions": [{"status": status, "competitors": teams}]}


def board(league, day, events=(), *, slug=None):
    return json.dumps({"leagues": [{"abbreviation": league.upper(), "slug": slug or league}],
                       "day": {"date": day.isoformat()}, "events": list(events)}).encode()


class FeedTests(unittest.TestCase):
    def setUp(self):
        self.temp = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(self.temp)
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=self.temp, USERPROFILE=self.temp, MYRECALL_ROOT=str(root)))
        self.enterContext(patch.object(feed, "_DATA", root / "data"))
        self.enterContext(patch.object(shield, "_STATE_PATH", root / "fixture-shield.json"))
        shield.install()
        self.day = date.today()
        self.now = int(datetime.combine(self.day, datetime.min.time(), timezone.utc).timestamp()) + 18 * 3600
        self.enterContext(patch.object(feed.time, "time", side_effect=lambda: self.now))
        self.stop = threading.Event()

    def test_no_subscription_polls_rarely_and_a_new_one_wakes_it(self):
        self.assertFalse(feed._tick(self.stop))
        waits = []
        real_wait = feed._WAKE.wait

        def wait(timeout=None):
            waits.append(timeout)
            if len(waits) == 1:
                feed.configure(["nba"])  # the user subscribes while the loop sleeps
            else:
                self.stop.set()
            return real_wait(0)
        with patch.object(feed._WAKE, "wait", side_effect=wait), \
                patch.object(self.stop, "wait", side_effect=lambda t=None: (waits.append(("poll", t)), self.stop.set())), \
                patch.object(feed, "_refresh"):
            feed.run(self.stop)
        self.assertEqual(waits[0], feed._IDLE_POLL)
        self.assertEqual(waits[1], ("poll", feed._POLL))  # subscribed: back to the normal cadence

    def fill(self, leagues, pages=None):
        pages = pages or {}
        feed.configure(leagues)
        def source(league, day, attempt, stop):
            feed._require_dispatch(league, day, attempt)
            return board(league, day, pages.get((league, day), []))
        with patch.object(shield, "_fetch_scoreboard", side_effect=source) as get:
            feed._tick(self.stop)
        return get

    def observe(self, league, game):
        if league not in feed.status()["leagues"]:
            feed.configure([league])
        with feed._database("rw") as db:
            db.execute("UPDATE score_pages SET due=0 WHERE league=? AND source_day=?", (league, self.day.isoformat()))
        attempt = feed._claim(league, self.day)
        with patch.object(shield, "_fetch_scoreboard", return_value=board(league, self.day, [game])):
            feed._refresh(league, self.day, attempt, self.stop)
        return feed.snapshot()["games"][0]

    def test_default_and_opt_ins_are_local_only(self):
        with patch.object(shield, "_fetch_scoreboard", side_effect=AssertionError("unexpected dispatch")):
            self.assertEqual(feed.snapshot()["leagues"], [])
            feed._tick(self.stop)
            self.assertFalse(feed._path().exists())
            for bad in ("nba", {"leagues": ["nba"]}, ["nba", "nba"], ["NBA"], ["nba", None], ["/custom"]):
                with self.subTest(bad=bad), self.assertRaises(ValueError):
                    feed.configure(bad)
            self.assertEqual(feed.configure(["nba"])["leagues"], ["nba"])
            self.assertTrue(feed.snapshot()["feeds"]["nba"]["stale"])
            self.assertEqual(feed.configure([])["leagues"], [])
            feed._tick(self.stop)
        for enabled in (True, False):
            shield.set_enabled(enabled)
            with patch.object(feed, "_DATA", Path(r"\\fixture.invalid\share\data")):
                self.assertFalse(feed.snapshot()["healthy"])
                with self.assertRaises(PermissionError):
                    feed.configure(["nba"])

    def test_live_idle_near_start_and_read_only_freshness(self):
        start = datetime.fromtimestamp(self.now + 17 * 60, timezone.utc)
        get = self.fill(["nba", "mlb"], {("nba", self.day): [event(self.day, "pre", start=start)]})
        self.assertEqual(get.call_count, 10)
        with patch.object(shield, "_fetch_scoreboard", side_effect=AssertionError("unexpected dispatch")):
            for _ in range(3):
                self.assertFalse(feed.snapshot()["feeds"]["nba"]["stale"])
                self.assertFalse(feed.status()["feeds"]["mlb"]["stale"])
            self.now += 119
            feed._tick(self.stop)
        self.now += 1
        with patch.object(shield, "_fetch_scoreboard", return_value=board("nba", self.day, [event(self.day)])) as live:
            feed._tick(self.stop)
            self.assertEqual(live.call_count, 1)
            self.now += 59
            feed._tick(self.stop)
            self.assertEqual(live.call_count, 1)
            self.now += 1
            feed._tick(self.stop)
            self.assertEqual(live.call_count, 2)
            self.now += 121
            shot = feed.snapshot()
            self.assertTrue(shot["feeds"]["nba"]["stale"])
            self.assertTrue(shot["games"][0]["stale"])
            self.assertFalse(shot["feeds"]["mlb"]["stale"])
            self.assertEqual(live.call_count, 2)

    def test_source_date_filter_and_per_league_failure(self):
        earlier = self.day - timedelta(days=2)
        frames = {("nhl", earlier): [event(earlier, gid="2")], ("nhl", self.day): [event(self.day)]}
        self.fill(["nhl", "wnba"], frames)
        shot = feed.snapshot()
        self.assertEqual([g["id"] for g in shot["games"]], ["99"])
        game = shot["games"][0]
        self.assertEqual(game["source"], "ESPN")
        self.assertTrue(game["source_url"].endswith(f"hockey/nhl/scoreboard?dates={self.day:%Y%m%d}"))
        self.assertNotIn("ignored.invalid", json.dumps(shot))
        self.assertEqual(shot["feeds"]["nhl"]["start_date"], (self.day - timedelta(days=1)).isoformat())
        self.now += 60
        with patch.object(shield, "_fetch_scoreboard", return_value=board("nfl", self.day)):
            feed._tick(self.stop)
        after = feed.snapshot()
        self.assertTrue(after["healthy"])
        self.assertTrue(after["feeds"]["nhl"]["error"])
        self.assertEqual(after["games"][0]["fetched_at"], game["fetched_at"])
        self.assertTrue(after["games"][0]["stale"])
        self.assertFalse(after["feeds"]["wnba"]["stale"])
        with self.assertRaises(ValueError):
            feed._games(board("nhl", earlier, []), "nhl", self.day)
        with self.assertRaises(ValueError):
            feed._games(board("nhl", self.day, [event(earlier)]), "nhl", self.day)

    def test_single_scheduled_claim_and_late_response(self):
        feed.configure(["nba"])
        with ThreadPoolExecutor(max_workers=4) as pool:
            claims = list(pool.map(lambda _: feed._claim("nba", self.day), range(8)))
        attempt, = [c for c in claims if c]
        def revoked(league, day, claim, stop):
            feed.configure([])
            feed.configure([league])
            return board(league, day, [event(day)])
        with patch.object(shield, "_fetch_scoreboard", side_effect=revoked):
            feed._refresh("nba", self.day, attempt, self.stop)
        self.assertEqual(feed.snapshot()["games"], [])
        with self.assertRaises(PermissionError):
            feed._require_dispatch("nba", self.day, attempt)

    def test_damaged_page_isolated_and_recovered_cold(self):
        self.fill(["nba", "wnba"], {("nba", self.day): [event(self.day)]})
        with feed._database("rw") as db:
            db.execute("UPDATE score_pages SET games='[{}]' WHERE league='nba' AND source_day=?",
                       (self.day.isoformat(),))
        shot = feed.snapshot()
        self.assertTrue(shot["feeds"]["nba"]["error"])
        self.assertFalse(shot["feeds"]["wnba"]["stale"])
        self.assertFalse(shot["games"])
        self.now += 60
        with patch.object(shield, "_fetch_scoreboard", return_value=board("nba", self.day, [
                event(self.day, "post", ("6-2", "4-4"))])):
            feed._tick(self.stop)
        recovered = feed.snapshot()
        self.assertFalse(recovered["feeds"]["nba"]["stale"])
        self.assertIsNone(recovered["games"][0]["home"]["postgame_record"])

    def test_new_finals_poll_for_fifteen_minutes_then_back_off(self):
        self.fill(["nba"], {("nba", self.day): [event(self.day)]})
        final = board("nba", self.day, [event(self.day, "post", ("6-2", "4-4"))])
        with patch.object(shield, "_fetch_scoreboard", return_value=final) as fetch:
            self.now += 60
            feed._tick(self.stop)
            self.now += 60
            feed._tick(self.stop)
            self.assertEqual(fetch.call_count, 2)
            self.now += feed._FINAL_WATCH
            # Inspect just this source day; idle neighbours are separately due.
            claim = feed._claim("nba", self.day)
            feed._refresh("nba", self.day, claim, self.stop)
            self.now += 60
            self.assertIsNone(feed._claim("nba", self.day))
            self.now += feed._IDLE - 60
            self.assertTrue(feed._claim("nba", self.day))

    def test_verified_transition_persistence_and_correction(self):
        self.observe("nba", event(self.day, "in"))
        final = self.observe("nba", event(self.day, "post", ("6-2", "4-4")))
        self.assertEqual(final["home"]["postgame_record"], "6-2")
        self.assertEqual(final["away"]["postgame_record"], "4-4")
        unchanged = self.observe("nba", event(self.day, "post", ("7-2", "5-4")))
        self.assertEqual(unchanged["home"]["postgame_record"], "6-2")
        self.assertEqual(unchanged["home"]["record"], "7-2")
        corrected = self.observe("nba", event(self.day, "post", ("7-2", "5-4"), ("17", "20")))
        self.assertIsNone(corrected["home"]["postgame_record"])
        self.assertIsNone(corrected["away"]["postgame_record"])

    def test_delayed_standings_confirm_only_within_final_watch(self):
        for elapsed, expected in ((60, "6-2"), (feed._FINAL_WATCH + 1, None)):
            with self.subTest(elapsed=elapsed):
                feed.configure([])
                self.observe("nba", event(self.day, "pre"))
                first = self.observe("nba", event(self.day, "post", ("5-2", None)))
                self.assertIsNone(first["home"]["postgame_record"])
                self.assertNotIn("_pending", first)
                self.now += elapsed
                later = self.observe("nba", event(self.day, "post", ("6-2", "4-4")))
                self.assertEqual(later["home"]["postgame_record"], expected)
                self.assertEqual(later["away"]["postgame_record"], "4-4" if expected else None)

    def test_missing_cold_contradictory_and_corrected_pending_baselines(self):
        cold = self.observe("nba", event(self.day, "post", ("5-2", "4-3")))
        self.assertIsNone(cold["home"]["postgame_record"])
        cold = self.observe("nba", event(self.day, "post", ("6-2", "4-4")))
        self.assertIsNone(cold["away"]["postgame_record"])
        feed.configure([])
        self.observe("nba", event(self.day, "in", (None, "4-3")))
        bad = self.observe("nba", event(self.day, "post", ("6-2", "4-5")))
        self.assertIsNone(bad["home"]["postgame_record"])
        self.assertIsNone(bad["away"]["postgame_record"])
        bad = self.observe("nba", event(self.day, "post", ("6-2", "4-4")))
        self.assertIsNone(bad["away"]["postgame_record"])
        feed.configure([])
        self.observe("nba", event(self.day, "in"))
        self.observe("nba", event(self.day, "post"))
        change = self.observe("nba", event(self.day, "post", ("6-2", "4-4"), scores=("23", "17")))
        self.assertIsNone(change["home"]["postgame_record"])

    def test_existing_cache_retracts_disputed_score_and_record_until_correction(self):
        self.observe("nba", event(self.day))
        final = event(self.day, "post", ("6-2", "4-4"))
        original = self.observe("nba", final)
        self.assertEqual(original["home"]["postgame_record"], "6-2")
        key = ("nba", self.day.isoformat())
        with feed._database("rw") as db:
            row = db.execute("SELECT games FROM score_pages WHERE league=? AND source_day=?", key).fetchone()
            games = json.loads(row["games"])
            games[0]["away"]["winner"] = True
            games[0]["detail"] = "Bears won"
            db.execute("UPDATE score_pages SET games=? WHERE league=? AND source_day=?", (json.dumps(games), *key))
        public = feed.snapshot()["games"][0]
        self.assertTrue(public["result_conflict"])
        self.assertFalse(public["completed"])
        self.assertFalse(public["detail"])
        for field in ("id", "date", "source", "fetched_at", "stale"):
            self.assertEqual(public[field], original[field])
        for side in ("home", "away"):
            self.assertEqual(public[side]["id"], original[side]["id"])
            for field in ("score", "record", "winner", "postgame_record"):
                self.assertIsNone(public[side][field])
        corrected = self.observe("nba", final)
        self.assertTrue(corrected["completed"])
        self.assertFalse(corrected.get("result_conflict"))
        self.assertEqual(corrected["home"]["score"], "20")
        self.assertIsNone(corrected["home"]["postgame_record"])

    def test_simultaneous_disagreeing_finals_on_one_or_two_pages(self):
        game = event(self.day, "post")
        other = event(self.day, "post", scores=("20", "21"))
        yesterday = self.day - timedelta(days=1)
        for pages in ({("nba", self.day): [game, other]},
                      {("nba", self.day): [game], ("nba", yesterday): [other]}):
            with self.subTest(pages=len(pages)):
                feed.configure([])
                self.fill(["nba"], pages)
                disputed, = feed.snapshot()["games"]
                self.assertTrue(disputed["result_conflict"])
                self.assertFalse(disputed["completed"])
                self.assertIsNone(disputed["home"]["score"])
                self.now += 1
                corrected = self.observe("nba", other)
                self.assertEqual(corrected["away"]["score"], "21")
                self.assertFalse(corrected.get("result_conflict"))

    def test_final_flags_ties_and_missing_scores(self):
        for league, scores, flags, expected in (
            ("nba", ("20", "0"), (None, None), "home"),
            ("nba", ("0", "17"), (False, None), "away"),
            ("nba", ("20", "17"), (True, False), "home"),
            ("nba", ("20", "17"), (False, False), "conflict"),
            ("nba", ("20", "17"), (None, True), "conflict"),
            ("nba", ("20", None), (True, True), "conflict"),
            ("nba", ("20", None), (True, None), None),
            ("nhl", ("2", "2"), (None, None), "conflict"),
            ("nfl", ("0", "0"), (False, None), "tie"),
            ("nfl", ("0", "0"), (True, None), "conflict"),
        ):
            with self.subTest(league=league, scores=scores, flags=flags):
                item = event(self.day, "post", scores=scores)
                for side, flag in zip(item["competitions"][0]["competitors"], flags):
                    if flag is not None:
                        side["winner"] = flag
                game, = feed._games(board(league, self.day, [item]), league, self.day)
                self.assertEqual(feed.final_outcome(game, league), expected)
                public = feed.checked_game(game, league)
                self.assertEqual(bool(public.get("result_conflict")), expected == "conflict")
                self.assertEqual(public["completed"], expected in ("home", "away", "tie"))


    def test_nhl_overtime_and_nfl_tie(self):
        self.observe("nhl", event(self.day, "in", ("3-2-0", "4-1-1")))
        final = self.observe("nhl", event(self.day, "post", ("4-2-0", "4-1-2"), period=4))
        self.assertEqual(final["away"]["postgame_record"], "4-1-2")
        feed.configure([])
        self.observe("nfl", event(self.day, "in", ("3-2", "4-1-1")))
        tie = self.observe("nfl", event(self.day, "post", ("3-2-1", "4-1-2"), scores=("10", "10")))
        self.assertEqual(tie["away"]["postgame_record"], "4-1-2")
        self.assertEqual(tie["home"]["postgame_record"], "3-2-1")

    def wire(self, response, *, on_tls=None, address="8.8.8.8", peer=None):
        raw = Mock()
        target = (address, 443)
        raw.getpeername.return_value = peer or target
        raw.makefile.side_effect = lambda *args: io.BytesIO(response)
        raw.connect.side_effect = lambda addr: sys.audit("socket.connect", raw, addr)
        def resolve(host, port, **kwargs):
            self.assertEqual((host, port), ("site.api.espn.com", 443))
            sys.audit("socket.getaddrinfo", host, port, 0, 1, 6)
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", target)]
        def tls(sock, *, server_hostname):
            self.assertIs(sock, raw)
            self.assertEqual(server_hostname, "site.api.espn.com")
            if on_tls:
                on_tls()
            return raw
        self.enterContext(patch.object(socket, "getaddrinfo", side_effect=resolve))
        self.enterContext(patch.object(socket, "socket", return_value=raw))
        self.enterContext(patch.object(ssl.SSLContext, "load_default_certs"))
        self.enterContext(patch.object(ssl.SSLContext, "wrap_socket", side_effect=tls))
        return raw

    def test_exact_public_wire_all_sports_and_no_provider_exception(self):
        sports = {"nhl": "hockey", "nba": "basketball", "nfl": "football", "mlb": "baseball", "wnba": "basketball"}
        raw = self.wire(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}")
        feed.configure(list(sports))
        with patch.dict(os.environ, HTTPS_PROXY="http://secret:credential@proxy.invalid", SSLKEYLOGFILE="unused"):
            for league, sport in sports.items():
                attempt = feed._claim(league, self.day)
                data = shield._fetch_scoreboard(league, self.day, attempt, self.stop)
                self.assertEqual(data, b"{}")
                expected = (f"GET /apis/site/v2/sports/{sport}/{league}/scoreboard?dates={self.day:%Y%m%d} HTTP/1.1\r\n"
                            "Host: site.api.espn.com\r\nAccept: application/json\r\nAccept-Encoding: identity\r\n"
                            "User-Agent: Capy-Scoreboard/1\r\nConnection: close\r\n\r\n")
                self.assertEqual(raw.sendall.call_args.args[0], expected.encode("ascii"))
        self.assertEqual(raw.sendall.call_count, 5)
        with self.assertRaises(PermissionError), shield.approved_provider(http.client.HTTPSConnection(shield._SCORE_HOST), lambda: None):
            self.fail("ESPN cannot receive arbitrary provider requests")

    def test_live_wire_is_a_single_revalidated_get_without_subscription(self):
        raw = self.wire(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}")
        self.assertTrue(shield.enabled())
        with patch.dict(os.environ, HTTPS_PROXY="http://secret:credential@proxy.invalid"):
            self.assertEqual(shield._fetch_live_scoreboard("nhl", self.day, self.stop), b"{}")
        self.assertEqual(raw.sendall.call_args.args[0],
                         (f"GET /apis/site/v2/sports/hockey/nhl/scoreboard?dates={self.day:%Y%m%d} HTTP/1.1\r\n"
                          "Host: site.api.espn.com\r\nAccept: application/json\r\nAccept-Encoding: identity\r\n"
                          "User-Agent: Capy-Scoreboard/1\r\nConnection: close\r\nCache-Control: no-cache\r\n\r\n").encode())
        for league, day in (("https://not-espn.invalid/", self.day), ("nhl", self.day - timedelta(days=32))):
            with self.assertRaises(ValueError):
                shield._fetch_live_scoreboard(league, day, self.stop)
        self.assertEqual(raw.sendall.call_count, 1)
        self.assertFalse(feed._path().exists())

    def test_historical_score_uses_a_new_provider_request(self):
        raw = self.wire(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}")
        earlier = self.day - timedelta(days=20)
        self.assertEqual(shield._fetch_live_scoreboard("nhl", earlier, self.stop), b"{}")
        self.assertIn(f"scoreboard?dates={earlier:%Y%m%d}".encode(), raw.sendall.call_args.args[0])
        self.assertIn(b"Cache-Control: no-cache", raw.sendall.call_args.args[0])
        self.assertFalse(feed._path().exists())

    def test_expanded_scores_use_fixed_public_paths_and_never_schedule(self):
        raw = self.wire(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}")
        routes = {
            "mls": ("soccer/usa.1", "&limit=100"),
            "ncaaf": ("football/college-football", "&groups=80&limit=100"),
            "ncaam": ("basketball/mens-college-basketball", "&groups=50&limit=100"),
            "ncaaw": ("basketball/womens-college-basketball", "&groups=50&limit=100"),
        }
        for league, (path, query) in routes.items():
            with self.subTest(league=league):
                with self.assertRaises(ValueError):
                    shield._fetch_scoreboard(league, self.day, "fixture", self.stop)
                self.assertEqual(shield._fetch_live_scoreboard(league, self.day, self.stop), b"{}")
                request = raw.sendall.call_args.args[0]
                self.assertTrue(request.startswith(f"GET /apis/site/v2/sports/{path}/scoreboard?dates={self.day:%Y%m%d}{query} ".encode()))
                self.assertIn(b"Cache-Control: no-cache", request)
        self.assertEqual(raw.sendall.call_count, 4)
        self.assertFalse(feed._path().exists())

    def test_mls_full_time_draw_and_same_score_with_winner_are_distinct(self):
        tied = event(self.day, state="post", status_name="STATUS_FULL_TIME", scores=("1", "1"))
        parsed, = feed._games(board("mls", self.day, [tied], slug="usa.1"), "mls", self.day)
        self.assertEqual(feed.final_outcome(parsed, "mls"), "tie")
        tied["competitions"][0]["competitors"][0]["winner"] = True
        parsed, = feed._games(board("mls", self.day, [tied], slug="usa.1"), "mls", self.day)
        self.assertEqual(feed.final_outcome(parsed, "mls"), "conflict")
        with self.assertRaises(ValueError):
            feed._games(board("mls", self.day, [tied], slug="eng.1"), "mls", self.day)

    def test_college_page_at_provider_limit_reports_partial_coverage(self):
        def fresh(league, day, stop):
            games = [event(day, gid=str(i + 1)) for i in range(100)] if day == self.day else []
            return board(league, day, games, slug="mens-college-basketball")

        with patch.object(shield, "_fetch_live_scoreboard", side_effect=fresh):
            result = feed.live_snapshot(["ncaam"], self.day)
        self.assertEqual(len(result["games"]), 100)
        self.assertIn("/basketball/mens-college-basketball/scoreboard?", result["games"][0]["source_url"])
        self.assertIsNotNone(result["feeds"]["ncaam"]["error"])
        self.assertIsNone(result["feeds"]["ncaam"]["start_date"])

    def test_live_snapshot_fetches_new_scores_and_never_reads_old_results(self):
        self.fill(["nhl"], {("nhl", self.day): [event(self.day, scores=("99", "88"))]})
        self.assertEqual(feed.snapshot()["games"][0]["home"]["score"], "99")

        def fresh(league, day, stop):
            self.assertEqual(league, "nhl")
            return board(league, day, [event(day, scores=("4", "2"))] if day == self.day else [])

        with patch.object(feed, "_database", side_effect=AssertionError("live query touched the cache")), \
                patch.object(shield, "_fetch_live_scoreboard", side_effect=fresh) as fetch:
            stats = feed.live_snapshot(["nhl"], self.day)
            self.assertEqual(stats["games"][0]["home"]["score"], "4")
            self.assertFalse(stats["games"][0]["stale"])
            self.assertEqual(fetch.call_count, 3)
            fetch.side_effect = TimeoutError("fixture outage")
            failed = feed.live_snapshot(["nhl"], self.day)
            self.assertEqual(failed["games"], [])
            self.assertIsNone(failed["feeds"]["nhl"]["fetched_at"])
            self.assertTrue(failed["feeds"]["nhl"]["error"])

    def test_revoke_after_tls_and_refuse_unclaimed_days(self):
        raw = self.wire(b"", on_tls=lambda: feed.configure([]))
        feed.configure(["nhl"])
        attempt = feed._claim("nhl", self.day)
        for delta, exc in ((6, ValueError), (1, PermissionError), (0, PermissionError)):
            with self.subTest(delta=delta), self.assertRaises(exc):
                shield._fetch_scoreboard("nhl", self.day + timedelta(days=delta), attempt, self.stop)
        raw.sendall.assert_not_called()

    def test_refuse_changed_headers_extra_body_and_private_or_wrong_peer(self):
        feed.configure(["nba"])
        attempt = feed._claim("nba", self.day)
        for addr, peer in (("127.0.0.1", None), ("8.8.8.8", ("127.0.0.1", 443))):
            raw = self.wire(b"", address=addr, peer=peer)
            with self.assertRaises(PermissionError):
                shield._fetch_scoreboard("nba", self.day, attempt, self.stop)
            raw.sendall.assert_not_called()
        raw = self.wire(b"")
        send = http.client.HTTPConnection.send
        for body in (False, True):
            def tamper(conn, data):
                if body:
                    send(conn, data)
                    send(conn, b"unapproved second write")
                else:
                    send(conn, data[:-2] + b"X-Extra: injected\r\n\r\n")
            with patch.object(http.client.HTTPConnection, "send", tamper), self.assertRaises(PermissionError):
                shield._fetch_scoreboard("nba", self.day, attempt, self.stop)
            self.assertEqual(raw.sendall.call_count, int(body))

    def test_reject_redirect_encoding_and_size(self):
        feed.configure(["nba"])
        attempt = feed._claim("nba", self.day)
        for first_line, headers, payload in (
            ("302 Redirect", "Location: https://other.invalid", b""),
            ("200 OK", "Content-Type: text/html", b"html"),
            ("200 OK", "Content-Type: application/json\r\nContent-Encoding: gzip", b"{}"),
            ("200 OK", "Content-Type: application/json\r\nContent-Length: 20000000", b""),
            ("200 OK", "Content-Type: application/json\r\nContent-Length: 8", b"{}"),
            ("200 OK", "Content-Type: application/json", b"1" * 64),
        ):
            wire = self.wire((f"HTTP/1.1 {first_line}\r\n{headers}\r\n\r\n").encode() + payload)
            with patch.object(shield, "_MAX_SCORE_RESPONSE", 32), self.assertRaises(ValueError):
                shield._fetch_scoreboard("nba", self.day, attempt, self.stop)
            self.assertEqual(wire.sendall.call_count, 1)


if __name__ == "__main__":
    unittest.main()

