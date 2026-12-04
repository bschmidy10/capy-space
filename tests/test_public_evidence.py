"""Synthetic public evidence. Each test gets a disposable cache and fixture providers."""
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


APP = Path(__file__).resolve().parents[1] / "app"


def tenure(person, start, end=None, rank="normal"):
    def time_snak(year):
        return [{"datavalue": {"value": {"time": f"+{year}-01-01T00:00:00Z", "precision": 11}}}]
    qualifiers = {"P580": time_snak(start)}
    if end:
        qualifiers["P582"] = time_snak(end)
    return {"rank": rank, "mainsnak": {"datavalue": {"value": {"id": person}}}, "qualifiers": qualifiers}


class PublicEvidenceTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        folder = stack.enter_context(tempfile.TemporaryDirectory())
        stack.enter_context(patch.dict(os.environ, LOCALAPPDATA=folder, USERPROFILE=folder, MYRECALL_ROOT=folder))
        stack.enter_context(patch.object(sys, "path", [str(APP), *sys.path]))
        spec = importlib.util.spec_from_file_location("fixture_public_web", APP / "websearch.py")
        web = importlib.util.module_from_spec(spec)
        stack.enter_context(patch.dict(sys.modules, fixture_public_web=web))
        spec.loader.exec_module(web)
        stack.callback(web.STORE.c.close)
        stack.callback(web.POOL.shutdown)
        self.web = web
        stack.enter_context(patch.object(web, "spec", return_value={}))
        stack.enter_context(patch.object(web.shieldpolicy, "enabled", return_value=False))
        stack.enter_context(patch.object(web, "find_teams", return_value=[]))
        stack.enter_context(patch.object(web._S, "get", side_effect=AssertionError("unmocked request")))

    def office(self, claims, search=None):
        w = self.web
        candidates = search if search is not None else [{"id":"Q1", "label":"Cedar Works"}]
        def entity(eid):
            if eid == "Q1":
                return {"labels":{"en":{"value":"Cedar Works"}}, "claims":{"P169":claims}}
            return {"labels":{"en":{"value":{"Q2":"Dana Vale", "Q3":"Remi Sol"}[eid]}}}
        self.enterContext(patch.object(w, "fetch", return_value={"search":candidates}))
        self.enterContext(patch.object(w, "_wd_entity", side_effect=entity))

    def test_reappointed_person_and_bound_followup(self):
        w = self.web
        self.office([tenure("Q2", 2002, 2007), tenure("Q2", 2024)])
        found = w.grounded_lookup(w.resolve_request("Who is the CEO of Cedar Works?"), {})
        self.assertIn("since 2024", found["answer"])
        self.assertNotIn("2002", found["answer"])
        self.assertIsInstance(found.get("turn"), str)
        reply = w.grounded_lookup(w.resolve_request("When did they take office?", found["turn"]), {})
        self.assertIn("Dana Vale", reply["answer"])
        self.assertIn("2024", reply["answer"])
        self.assertEqual(reply["sources"], found["sources"])
        self.assertEqual(reply["turn"], found["turn"])
        with patch.object(w.time, "time", return_value=w.time.time() + 1801):
            expired = w.grounded_lookup(w.resolve_request("When did they start?", reply["turn"]), {})
            self.assertEqual(expired["outcome"], "ambiguous_identity")
        fresh = w.resolve_request("Who is the CEO of Copper Tools?", found["turn"])
        self.assertFalse(fresh.prior)

    def test_future_successor_is_not_the_current_holder(self):
        w = self.web
        self.office([tenure("Q2", 2024), tenure("Q3", datetime.now().year+2, rank="preferred")])
        found = w.wikidata_fact("Who is the CEO of Cedar Works?")
        self.assertEqual(found["facts"]["who"], "Dana Vale")

    def test_ambiguous_names_or_historical_roles_have_no_current_direct_answer(self):
        w = self.web
        self.office([tenure("Q2", 2024)], [{"id":key, "label":"Cedar Works"} for key in ("Q1","Q4")])
        self.assertIsNone(w.wikidata_fact("Who is the CEO of Cedar Works?"))
        self.assertIsNone(w.wikidata_fact("Who was the CEO of Cedar Works in 2005?"))

    def test_expired_office_handle_requests_identity(self):
        w = self.web
        req = w.resolve_request("When did she take office?", "e"*32)
        with patch.object(w, "lookup", side_effect=AssertionError("unbound lookup")):
            self.assertEqual(w.grounded_lookup(req, {})["outcome"], "ambiguous_identity")

    def test_overall_record_on_exact_final_is_not_postgame_evidence(self):
        w = self.web
        team = {"id":"1", "name":"Harbor Kites", "league":"nba"}
        game = {"id":"5", "league":"nba", "date":"2021-05-15T20:00:00Z", "state":"post", "completed":True,
                "away":{"id":"1","score":"88","winner":True,"record":"30-12"},
                "home":{"id":"9","score":"77","winner":False}}
        req = w.GroundedRequest("Their record after that game?", time="after_event", prior={"team":team,"event":game})
        with patch.object(w, "scoreboard", return_value=[game]):
            self.assertEqual(w._record_answer(req).get("reason"), "absent_evidence")
            game["away"]["postgame_record"] = "8-4"
            self.assertIn("8-4", w._record_answer(req)["answer"])

    def test_non_sports_historical_record_routes_by_subject(self):
        w = self.web
        q = "What was the record temperature in Harbor City yesterday?"
        with patch.object(w, "weather", return_value={"need":"No historical observation in fixture."}) as forecast:
            info = w.grounded_lookup(w.resolve_request(q), {})
        forecast.assert_called_once()
        self.assertEqual(info["kind"], "weather")

    def test_no_cache_only_current_claim_or_unrelated_numeric_passage(self):
        w = self.web
        w.STORE.add_page("https://example.invalid/notice", "Lantern ferry service",
                         "Lantern ferry service was suspended at the last check.")
        with patch.object(w, "_fast_search", return_value=([],{})):
            result = w.gather("Is Lantern ferry service suspended right now?")
        self.assertEqual((result["context"],result["sources"]), ("",[]))
        self.assertEqual(w.passages("How much is alabaster?", [{"text":"Plywood weighs 62 pounds."}], 1), [])
        self.assertTrue(w.passages("How much is alabaster?", [{"text":"Alabaster costs 37 credits."}], 1))

    def test_disabled_sources_abstain_for_live_facts_without_consulting_providers(self):
        w = self.web
        questions = ("Who is the CEO of Cedar Works?", "Weather tomorrow in Harbor City?",
                     "What was the record temperature in Harbor City yesterday?", "Current share price of Cedar Works?")
        with patch.object(w, "lookup", side_effect=AssertionError("source disabled")):
            for shield in (True, False):
                with patch.object(w.shieldpolicy, "enabled", return_value=shield):
                    for q in questions:
                        with self.subTest(q=q, shield=shield):
                            r = w.grounded_lookup(w.resolve_request(q), {"web_auto":False})
                            self.assertEqual(r["outcome"], "source_disabled")
                            self.assertFalse(r["answer"])
                    for q in ("Write a poem about snow tomorrow.", "How does a thermometer work?",
                              "What did I see on my screen yesterday?"):
                        self.assertIsNone(w.grounded_lookup(w.resolve_request(q), {"web_auto":False}))

    def test_titles_without_passages_are_not_cited_as_answers(self):
        w = self.web
        empty = {"title":"Alder bulletin","site":"example.invalid","url":"https://example.invalid/1",
                 "snippet":"", "_noread":True}
        full = dict(empty, url="https://example.invalid/2", snippet="The Alder exhibit opens in May.")
        with patch.object(w, "_fast_search", return_value=([empty, full], {})):
            r = w.gather("When does the Alder exhibit open?")
        self.assertEqual([s["url"] for s in r["sources"]], [full["url"]])
        self.assertTrue(r["context"].startswith("[1]"))
        with patch.object(w, "_fast_search", return_value=([empty], {})):
            r = w.gather("When does the Alder exhibit open?")
        self.assertFalse(r["context"])
        self.assertFalse(r["sources"])

    def test_explicit_weather_region_cannot_fall_back_to_another(self):
        w = self.web
        result = {"name":"Portland","admin1":"Oregon","country":"United States","country_code":"US",
                  "latitude":45.5,"longitude":-122.7}
        with patch.object(w, "fetch", return_value={"results":[result]}):
            self.assertIsNone(w.geocode("Portland, Maine"))
            self.assertEqual(w.geocode("Portland, Oregon")["region"], "Oregon")
            self.assertEqual(w.geocode("Portland, OR")["region"], "Oregon")
            self.assertEqual(w.weather_place("Will it rain in portland, maine tomorrow?").casefold(), "portland, maine")

    def test_forecast_does_not_answer_yesterday_with_today_or_a_missing_day_with_today(self):
        w = self.web
        now = datetime.now(timezone.utc)
        current = {"time":now.isoformat(),"temperature_2m":31,"apparent_temperature":30,"weather_code":0,
                   "wind_speed_10m":2,"relative_humidity_2m":58}
        daily = {"time":[now.date().isoformat()],"temperature_2m_max":[47],"temperature_2m_min":[30],
                 "weather_code":[0],"precipitation_probability_max":[0]}
        place = {"name":"Harbor City","region":"Maine","country":"US","lat":44,"lon":-70}
        with patch.object(w, "geocode", return_value=place), patch.object(w, "fetch", return_value={"current":current,"daily":daily}):
            for period in ("yesterday", "tomorrow", "on April 27, 2016", (now + timedelta(days=3)).strftime("%A")):
                with self.subTest(period=period):
                    r = w.weather("What is the weather in Harbor City " + period + "?")
                    self.assertTrue(r.get("need"))
                    self.assertFalse(r.get("answer"))
            self.assertIn("31", w.weather("Weather today in Harbor City")["answer"])
            current["time"] = now.replace(tzinfo=None).isoformat()
            self.assertEqual(w.weather("Weather right now in Harbor City")["reason"], "absent_evidence")

    def test_weather_followup_preserves_snow_question_and_does_not_call_rain_snow(self):
        w = self.web
        token = "f"*32
        w.STORE.put("turn:"+token, {"kind":"weather", "q":"Will it snow in Harbor City today?"})
        req = w.resolve_request("What about tomorrow?", token)
        self.assertIn("snow", req.query.lower())
        now = datetime.now(timezone.utc)
        current = {"time":now.isoformat(),"temperature_2m":56,"apparent_temperature":56,"weather_code":61,
                   "wind_speed_10m":2,"relative_humidity_2m":58}
        days = [now.date().isoformat(), (now+timedelta(days=1)).date().isoformat()]
        daily = {"time":days,"temperature_2m_max":[60,62],"temperature_2m_min":[50,52],
                 "weather_code":[61,61],"precipitation_probability_max":[80,85]}
        place = {"name":"Harbor City","region":"Maine","country":"US","lat":44,"lon":-70}
        with patch.object(w, "geocode", return_value=place), patch.object(w, "fetch", return_value={"current":current,"daily":daily}):
            result = w.weather(req.query)
            self.assertNotRegex(result["answer"].lower(), r"^yes|85% chance of snow")
            self.assertIn("snow", result["answer"].lower())
            daily["precipitation_probability_max"][1] = None
            self.assertEqual(w.weather("Will it rain tomorrow in Harbor City?")["reason"], "absent_evidence")
