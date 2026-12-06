"""Offline synthetic ESPN snapshot contract and conversation regressions."""
from copy import deepcopy
from datetime import date
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import scoreanswers as qa

DAY = "2026-11-28"
LAST = "2026-11-27"
AT = 1795900200


def side(id, name, full, abbr, score, record=None, post=None):
    return dict(id=id, name=name, full=full, abbr=abbr, score=score, winner=None, record=record, postgame_record=post)


def game(id, league, day, away, home, state="post", detail="Final"):
    return dict(id=id, league=league, local_date=day, date=day+"T23:00:00+00:00", state=state,
                completed=state=="post", away=away, home=home, detail=detail, source="ESPN",
                source_url="https://fixture.invalid/unused", fetched_at=AT, stale=False)


def fixture():
    bulls = side("4","Bulls","Chicago Bulls","CHI","105","18-8","8-5")
    knicks = side("18","Knicks","New York Knicks","NY","110","16-10","9-4")
    bucks = side("15","Bucks","Milwaukee Bucks","MIL","70","16-11")
    today = game("102","nba",DAY,bucks,dict(bulls,score="71",postgame_record=None),"in","3rd quarter")
    last = game("101","nba",LAST,bulls,knicks)
    last["date"] = "2026-11-28T03:30:00+00:00"  # previous device day
    hockey = game("101","nhl",LAST,side("4","Rangers","New York Rangers","NYR","3","9-4-2","9-4-2"),
                  side("18","Bruins","Boston Bruins","BOS","2"))
    feeds = {lg:dict(stale=False,fetched_at=AT,error=None,start_date=LAST,end_date="2026-11-29")
             for lg in ("nba","nhl")}
    return dict(leagues=list(feeds), available=list(qa.LEAGUES), healthy=True, feeds=feeds, today=DAY,
                games=[today,last,hockey])


class ScoreAnswers(unittest.TestCase):
    def setUp(self):
        self.snap = fixture()
        self.enterContext(patch.object(socket,"socket",side_effect=AssertionError("network access")))
        self.enterContext(patch.object(socket,"getaddrinfo",side_effect=AssertionError("DNS access")))
        self.enterContext(patch.object(qa,"_handles",qa.OrderedDict()))

    def ask(self,q,previous=None):
        r = qa.answer(q,previous,self.snap)
        self.assertIsInstance(r,dict,q)
        self.assertEqual(set(r),{"answer","turn","outcome"})
        if r["turn"] is not None:
            self.assertRegex(r["turn"],r"^[0-9a-f]{32}$")
        return r

    def test_router_is_pure_and_excludes_other_tasks(self):
        for q in ("Bulls last night","Did the Bulls win last night?","Live NBA scores","Who won last night?",
                  "which hockey teams are playing today?","What's the score?","NHL","Did they win last night?",
                  "What was their record after that game?", "Chicago Bulls vs New York Knicks on November 27"):
            self.assertTrue(qa.matches(q),q)
        for q in ("my credit score", "record my screen", "what was my test score?", "What's the weather in Chicago?",
                  "look up my files", "how about sushi?", "I paid my bills today", "turn the heat on", None):
            self.assertFalse(qa.matches(q),q)
            self.assertIsNone(qa.answer(q,None,self.snap))
        self.assertFalse(qa._handles)

    def test_no_subscriptions_and_missing_requested_league(self):
        for snap in (dict(self.snap,leagues=[]), self.snap):
            r=qa.answer("NFL scores",None,snap)
            self.assertEqual(r["outcome"],"source_disabled")
            self.assertIsNone(r["turn"])
            self.assertIn("Plugins → Sports Scores → choose leagues → Apply",r["answer"])

    def test_pending_first_update_is_not_reported_as_an_unknown_team(self):
        self.snap.update(games=[], feeds={"nba": {"fetched_at": None}})
        pending = self.ask("What's the Bulls score today?")
        self.assertEqual(pending["outcome"], "unavailable")
        self.assertIn("waiting for their first ESPN update", pending["answer"])
        self.snap["feeds"]["nba"]["error"] = "Feed unavailable"
        self.assertIn("retry automatically", self.ask("What's the Bulls score today?")["answer"])
        self.snap["feeds"]["nba"].update(fetched_at=AT, error=None)
        self.assertIn("couldn't find that team", self.ask("What's the Bulls score today?")["answer"])

    def test_live_route_requests_fresh_scores_only_for_public_score_questions(self):
        import scorefeed
        today = date.today()
        snapshot = dict(self.snap, live=True)
        with patch.object(scorefeed, "live_snapshot", return_value=snapshot) as fetch:
            self.assertIsNone(qa.live_answer("What was my test score?", None))
            fetch.assert_not_called()
            self.assertIn("ESPN live request", qa.live_answer("NBA scores today", None)["answer"])
            fetch.assert_called_once_with(["nba"], today, today=today)
            self.assertIn("ESPN live request", qa.live_answer("NBA scores today", None)["answer"])
            self.assertEqual(fetch.call_count, 2)

    def test_college_and_mls_names_select_only_the_requested_live_feeds(self):
        import scorefeed
        today = date.today()
        stubs = {
            "FBS scores today": ["ncaaf"],
            "NCAA women's basketball scores today": ["ncaaw"],
            "Men's college basketball yesterday": ["ncaam"],
            "College basketball scores today": ["ncaam", "ncaaw"],
            "Major League Soccer scores today": ["mls"],
            "MLS and NHL scores today": ["mls", "nhl"],
        }
        with patch.object(scorefeed, "live_snapshot", return_value=dict(self.snap, live=True)) as fetch:
            for question, leagues in stubs.items():
                with self.subTest(question=question):
                    self.assertIsNotNone(qa.live_answer(question, None))
                    self.assertEqual(fetch.call_args.args[0], leagues)

    def test_historical_mls_followup_reloads_the_same_league_and_day(self):
        import scorefeed
        from datetime import timedelta
        today = date.today()
        yesterday = today - timedelta(days=1)
        day = yesterday.isoformat()
        away = side("4", "Whitecaps", "Vancouver Whitecaps", "VAN", "1")
        home = side("18", "City", "St. Louis City SC", "STL", "1")
        match = game("800", "mls", day, away, home)
        snap = dict(self.snap, live=True, today=today.isoformat(), leagues=["mls"], games=[match],
                    feeds={"mls": dict(fetched_at=AT, start_date=day, end_date=day)})
        with patch.object(scorefeed, "live_snapshot", return_value=snap) as fetch:
            first = qa.live_answer("MLS scores yesterday", None)
            self.assertIn("St. Louis City SC 1", first["answer"])
            second = qa.live_answer("Who won?", first["turn"])
            self.assertIn("The teams tied", second["answer"])
            self.assertEqual(fetch.call_count, 2)
            fetch.assert_called_with(["mls"], yesterday, today=today)

    def test_last_night_reselects_date_then_record_pins_exact_event(self):
        now = self.ask("What's the Bulls score today?")
        self.assertIn("71",now["answer"])
        last = self.ask("Did they win last night?",now["turn"])
        self.assertIn("Chicago Bulls lost",last["answer"])
        self.assertIn("Knicks 110",last["answer"])
        self.assertIn(LAST,last["answer"])
        r = self.ask("What was their record after that game?",last["turn"])
        self.assertIn("8-5",r["answer"])
        self.assertNotIn("18-8",r["answer"])
        self.assertNotIn("9-4-2",r["answer"])
        self.assertIn("ESPN",r["answer"])
        self.assertIn("as of",r["answer"])

    def test_grounded_record_reads_corrections_and_never_borrows_next_game(self):
        turn = self.ask("Bulls last night")["turn"]
        last = self.snap["games"][1]
        last["away"]["postgame_record"] = "7-6"
        self.assertIn("7-6",self.ask("Their record after that game?",turn)["answer"])
        current = self.snap["games"][0]
        current.update(state="post",completed=True)
        current["home"]["postgame_record"]="8-6"
        for missing in (None,"","unverified",5):
            last["away"]["postgame_record"]=missing
            r=self.ask("What was their record after that game?",turn)
            self.assertEqual(r["outcome"],"unavailable")
            self.assertNotIn("8-6",r["answer"])
            self.assertNotIn("18-8",r["answer"])
        last["away"]["postgame_record"]="7-6"
        last["completed"]=False
        self.assertNotIn("7-6",self.ask("What was their record after that game?",turn)["answer"])
        self.snap["games"].remove(last)
        r=self.ask("What was their record after that game?",turn)
        self.assertEqual(r["outcome"],"unavailable")
        self.assertNotIn("8-6",r["answer"])

    def test_disputed_final_and_followups_recheck_the_event(self):
        turn = self.ask("Bulls last night")["turn"]
        last = self.snap["games"][1]
        last["away"]["winner"] = True
        last["detail"] = "Bulls won by 99"
        for question in ("Did they win last night?", "Did the Bulls lose last night?",
                         "Who won the NBA games last night?", "NBA scores last night",
                         "What was their record after that game?", "Bulls last game"):
            with self.subTest(question=question):
                reply = self.ask(question, turn)
                self.assertEqual(reply["outcome"], "conflicting_evidence")
                self.assertIn("Conflicting result for Chicago Bulls at New York Knicks", reply["answer"])
                self.assertIn("ESPN", reply["answer"])
                self.assertNotRegex(reply["answer"], r"\b(?:won|lost|tied|105|110|8-5|18-8|Final)\b")
        mixed = self.ask("Who won last night?")["answer"]
        self.assertIn("Conflicting result", mixed)
        self.assertIn("New York Rangers won", mixed)
        self.assertEqual(last["away"]["score"], "105")
        last["away"]["winner"] = False
        last["detail"] = "Final"
        self.assertIn("Chicago Bulls lost by 5", self.ask("Did they win last night?", turn)["answer"])
        self.assertIn("8-5", self.ask("Their record after that game?", turn)["answer"])

    def test_same_event_with_two_simultaneous_finals_waits_for_newer_evidence(self):
        final = self.snap["games"][1]
        turn = self.ask("Bulls last night")["turn"]
        correction = deepcopy(final)
        correction["away"].update(score="115", postgame_record=None)
        self.snap["games"].append(correction)
        for order in (list, reversed):
            self.snap["games"] = list(order(self.snap["games"]))
            reply = self.ask("Did they win last night?", turn)
            self.assertEqual(reply["outcome"], "conflicting_evidence")
            self.assertNotRegex(reply["answer"], r"\b(?:won|lost|105|110|115)\b")
        correction["fetched_at"] += 1
        self.assertIn("Chicago Bulls won by 5", self.ask("Did they win last night?", turn)["answer"])
        self.assertEqual(self.ask("Their record after that game?", turn)["outcome"], "unavailable")

    def test_same_score_with_disputed_records_can_only_confirm_the_score(self):
        self.snap["games"] = [self.snap["games"][1]]
        final = self.snap["games"][0]
        other = deepcopy(final)
        other["away"].update(record="1-1", postgame_record="2-2")
        self.snap["games"].append(other)
        turn = self.ask("Did the Bulls win last night?")["turn"]
        self.assertIn("Bulls lost", self.ask("Did they win last night?", turn)["answer"])
        for question in ("Their record after that game?", "And their record now?"):
            self.assertEqual(self.ask(question, turn)["outcome"], "unavailable")

    def test_disputed_listing_cannot_supply_overall_or_doubleheader_summary(self):
        turn = self.ask("Bulls last night")["turn"]
        last = self.snap["games"][1]
        last["fetched_at"] = AT + 10
        last["home"]["winner"] = False
        overall = self.ask("And their record now?", turn)
        self.assertEqual(overall["outcome"], "conflicting_evidence")
        self.assertNotIn("18-8", overall["answer"])
        self.snap["games"][0]["fetched_at"] = AT + 11
        self.assertIn("18-8 overall", self.ask("And their record now?", turn)["answer"])
        other = deepcopy(last)
        other.update(id="103", date="2026-11-28T04:30:00+00:00")
        other["home"]["winner"] = True
        self.snap["games"].append(other)
        choice = self.ask("What was the Bulls record after the November 27 games?")
        self.assertEqual(choice["outcome"], "clarify")
        self.assertIn("Game 1. Conflicting result", choice["answer"])
        selected = self.ask("Game 1", choice["turn"])
        self.assertEqual(selected["outcome"], "conflicting_evidence")
        self.assertNotIn("8-5", selected["answer"])


    def test_short_clarification_resolves_against_the_original_local_day(self):
        r = self.ask("Did New York win last night?")
        clarified = self.ask("New York Knicks", r["turn"])
        self.assertIn("New York Knicks won", clarified["answer"])
        self.assertIn("9-4", clarified["answer"])
        self.assertNotIn("Rangers", clarified["answer"])
        self.assertFalse(qa.matches("how about sushi?", clarified["turn"]))

    def test_unknown_subject_or_opponent_never_substitutes_another_game(self):
        for q in ("Did Seattle win last night?", "Did the Knicks beat Seattle last night?",
                  "Bulls vs Ravens last night", "What were the Wolves scores?"):
            reply = self.ask(q)
            self.assertEqual(reply["outcome"], "unavailable", q)
            self.assertNotIn("Knicks 110", reply["answer"])
        self.assertIsNone(qa.answer("Did my friend win the lottery?", None, self.snap))
        self.assertNotIn("8-5", self.ask("What was the Bulls record before the game last night?")["answer"])

    def test_year_boundary_and_unreadable_cache(self):
        self.snap["today"] = "2027-01-01"
        old = self.snap["games"][1]
        old.update(local_date="2026-12-31", date="2027-01-01T03:00:00Z")
        for q in ("Bulls last night", "Did the Bulls win on December 31?"):
            self.assertIn("Knicks 110", self.ask(q)["answer"])
        self.snap.update(healthy=False, leagues=[])
        self.assertEqual(self.ask("NBA scores")["outcome"], "unavailable")

    def test_current_overall_is_labelled_as_observed(self):
        turn=self.ask("Bulls last night")["turn"]
        self.assertIn("18-8 overall",self.ask("And their record now?",turn)["answer"])
        self.snap["games"][0]["home"]["record"]="18-9"
        self.assertEqual(self.ask("And their record now?",turn)["outcome"],"unavailable")

    def test_requested_device_calendar_date_not_utc_event_day(self):
        for day in ("Nov. 27, 2026","November 27th","27 November 2026","11/27/2026","2026-11-27","last Friday"):
            self.assertIn("Knicks 110",self.ask("Bulls score on "+day)["answer"])
        self.assertEqual(self.ask("Bulls score on November 31")["outcome"],"clarify")
        self.assertEqual(self.ask("Bulls score on November 14")["outcome"],"unavailable")

    def test_ambiguous_market_pair_and_pronouns_require_focus(self):
        r=self.ask("Did New York win last night?")
        self.assertEqual(r["outcome"],"clarify")
        self.assertIn("New York Rangers",r["answer"])
        self.assertIn("New York Knicks",r["answer"])
        exact=self.ask("New York Knicks score last night")
        self.assertNotIn("Rangers",exact["answer"])
        pair=self.ask("Bulls vs Knicks last night")
        self.assertEqual(self.ask("What was their record after that game?",pair["turn"])["outcome"],"clarify")
        named=self.ask("Did the Bulls beat the Knicks last night?")
        self.assertIn("Bulls lost",named["answer"])

    def test_doubleheader_never_guesses_record(self):
        extra=deepcopy(self.snap["games"][1])
        extra.update(id="103",date="2026-11-28T04:30:00+00:00")
        extra["away"]["postgame_record"]="9-5"
        self.snap["games"].append(extra)
        r=self.ask("What was the Bulls record after the November 27 games?")
        self.assertEqual(r["outcome"],"clarify")
        self.assertIn("Game 2",r["answer"])
        selected=self.ask("Game 2",r["turn"])
        self.assertIn("9-5",self.ask("Their record after that game?",selected["turn"])["answer"])

    def test_live_list_stale_and_incomplete_coverage(self):
        self.snap["games"][0]["stale"]=True
        self.snap["feeds"]["nba"]["stale"]=True
        self.snap["feeds"]["nhl"].update(stale=True,fetched_at=None,error="unavailable")
        r=self.ask("Live scores")
        self.assertIn("Last reported live",r["answer"])
        self.assertIn("3rd quarter",r["answer"])
        self.assertNotIn("Knicks",r["answer"])
        self.assertIn("stale",r["answer"])
        self.assertIn("unavailable NHL",r["answer"])
        self.snap["games"]=[]
        self.assertEqual(self.ask("Live NHL scores")["outcome"],"unavailable")
        self.assertIn("Bulls",qa.answer("Which NBA teams are playing today?",None,fixture())["answer"])

    def test_scheduled_and_unconfirmed_never_claim_a_win(self):
        current=self.snap["games"][0]
        for state, detail in (("pre","8 PM"),("in","Halftime"),("post","Postponed")):
            current.update(state=state,detail=detail,completed=False)
            r=self.ask("Did the Bulls win today?")
            self.assertIn("No confirmed final",r["answer"])
            self.assertNotIn("Bulls won",r["answer"])

    def test_handles_are_opaque_bounded_expire_and_disbelieve_client_facts(self):
        with patch.object(qa,"_CAP",2),patch.object(qa.time,"monotonic",return_value=100):
            first=self.ask("Bulls last night")["turn"]
            second=self.ask("Bulls last night")["turn"]
            third=self.ask("Bulls last night")["turn"]
            self.assertNotEqual(second,third)
            self.assertNotIn(first,qa._handles)
            stored=repr(qa._handles)
            for secret in ("Chicago","Bulls","18-8","8-5",LAST,"last night"):
                self.assertNotIn(secret,stored)
        with patch.object(qa.time,"monotonic",return_value=100+qa._TTL):
            for forged in (third, {"scoreboard":True,"game":"101","team":"4","postgame_record":"999-0"},
                           ["Bulls"],"a"*32):
                r=self.ask("What was their record after that game?",forged)
                self.assertEqual(r["outcome"],"clarify")
                self.assertNotIn("8-5",r["answer"])
                self.assertNotIn("999-0",r["answer"])


if __name__ == "__main__":
    unittest.main()
