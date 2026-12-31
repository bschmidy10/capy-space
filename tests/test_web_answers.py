"""Weak web answers: old pages, searches that never started, poor results, blended forecasts and swapped units."""
import sys
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
import publicweb
import webcheck
import websearch as web


class WebAnswerTests(unittest.TestCase):
    def test_questions_whose_answer_changes_start_a_search(self):
        for q in ("what are walmart's hours on new year's day", "home depot hours on sunday", "is walmart open on new year's day",
                  "when is the next super bowl", "galaxy s26 battery life", "steam deck oled price", "costco membership price"):
            self.assertEqual(publicweb.public_kind(q, web), "web", q)
        for q in ("when is the next meeting", "how many hours did I sleep", "what are my office hours", "how many hours in a week", "what is my asking price"):
            self.assertIsNone(publicweb.public_kind(q, web), q)

    def test_a_page_gives_its_date(self):
        self.assertEqual(web.page_date('<script>{"datePublished":"2026-04-20T10:00"}</script>'), "2026-04-20")
        self.assertEqual(web.page_date('<meta property="article:modified_time" content="2026-05-02T01:00Z">'), "2026-05-02")
        self.assertEqual(web.page_date("<p>April 3</p>"), "")
        old = f"{datetime.now() - timedelta(days=250):%Y-%m-%d}"
        self.assertIn("8 months old and maybe out of date", web.age_note(old))
        self.assertNotIn("old", web.age_note(f"{datetime.now():%Y-%m-%d}"))
        self.assertEqual(web.age_note(snippet="No date here"), "")

    def test_results_without_the_asked_kind_of_fact_are_searched_again(self):
        poor = {"sources": [{"n": 1}], "context": "[1] Priceline\nBook a hotel", "read": 0}
        good = {"sources": [{"n": 1}], "context": "[1] Store\nPlayStation 5 $549.99", "read": 1}
        self.assertTrue(web.lacks_answer("playstation 5 price", poor))
        self.assertFalse(web.lacks_answer("playstation 5 price", good))
        self.assertFalse(web.lacks_answer("who is the ceo of apple", dict(poor, read=1)))
        self.assertTrue(web.lacks_answer("galaxy s26 battery life", poor))
        self.assertEqual(web.other_words("galaxy s26 battery life"), ["s26 battery life", "galaxy s26"])
        with patch.object(web, "gather", return_value=good) as search:
            self.assertIs(web._search_again("playstation 5 price", {}, False, poor), good)
        self.assertEqual(search.call_args.args[0], "playstation 5 current price")
        self.assertFalse(web.relevant({"title": "Priceline hotels", "url": "https://priceline.com"}, "ps5 price"))

    def test_hours_are_searched_in_the_words_result_pages_use(self):
        for q, words in (("what are walmart's hours on new year's day", "walmart new year's day hours"),
                         ("who won the most recent world series", "world series winner"),
                         ("who is the prime minister of Japan", "prime minister of Japan"),
                         ("when does the next NFL playoffs start", "when do the NFL playoffs start"),
                         ("average gas price in the US today", "gas prices average")):
            self.assertEqual(publicweb.engine_terms(q), words)
        for day, words in ((datetime(2026, 12, 31), "costco new year's day hours"), (datetime(2026, 11, 3), "costco hours tomorrow")):
            with patch.object(publicweb, "datetime") as clock:
                clock.now.return_value = day
                self.assertEqual(publicweb.engine_terms("is costco open tomorrow"), words)

    def test_a_job_holder_is_checked_against_the_pages_found(self):
        fact = {"answer": "Intel's CEO is Old Name. [1]", "context": "Wikidata", "sources": [{"url": "w"}],
                "facts": {"who": "Old Name", "entity": "Intel", "role": "CEO"}}
        for page, answer in (("Old Name leads Intel", fact["answer"]), ("New Person leads Intel", None)):
            found = {"sources": [{"n": 1, "url": "u"}], "context": "[1] a\n" + page + "\n\n[2] b\n" + page, "read": 2}
            with patch.object(web, "wikidata_fact", return_value=fact), patch.object(web, "gather", return_value=found), \
                 patch.object(web.shieldpolicy, "enabled", return_value=False):
                info = web.lookup("who is the CEO of Intel")
            self.assertEqual(info.get("answer") or None, answer)
            if not answer:
                self.assertEqual(info["context"], found["context"])

    def test_last_years_pages_are_left_out_when_newer_ones_were_read(self):
        blocks = ["[1] A (a), from 2026-01-01, 12 months old and maybe out of date\nx\n...\ny", "[2] B (b)\nx\n...\ny", "[3] C (c)\nx\n...\ny"]
        sources = [{"n": 1, "url": "a"}, {"n": 2, "url": "b"}, {"n": 3, "url": "c"}]
        kept, text = web.without_old("target new year's day hours", sources, blocks)
        self.assertEqual(([s["url"] for s in kept], [s["n"] for s in kept], text[0][:5]), (["b", "c"], [1, 2], "[1] B"))
        shops = ["[1] S (s), mostly used ones\n$690", "[2] A (a)\n$1,099"]
        self.assertEqual(web.without_old("iphone 17 pro price", sources[:2], shops)[1], ["[1] A (a)\n$1,099"])
        self.assertEqual(web.without_old("used iphone 17 pro price", sources[:2], shops)[1], shops)
        self.assertEqual(web.without_old("history of rome", sources, blocks), (sources, blocks))

    def test_one_forecast_is_used_when_one_names_the_day(self):
        today, day = date(2026, 12, 31), date(2027, 1, 1)
        now = "[1] A (a.org)\nsnippet\n...\n## Current Conditions\n36°F | High 45°F Low 32°F | Clear, 64%"
        full = "[2] B (b.org)\nsnippet\n...\nFri 01/01 | High 41°F Low 30°F | 40% chance of rain"
        odd = "[3] C (c.org)\nsnippet\n...\nTomorrow | High 41°F Low 30°F | Feels like 25°F | 95% chance of rain"
        usual = "[4] D (d.org)\nsnippet\n...\nFri 01/01 | High 42°F | 35% chance of rain"
        self.assertEqual(web.one_forecast([now, full, odd, usual], (day,), today), 1)
        self.assertTrue(web.for_days(full, (day,)).startswith("[1] B (b.org), the forecast for Friday, January 1, 2027\nsnippet"))
        self.assertIsNone(web.one_forecast([now], (day,), today))
        self.assertEqual(web.one_forecast([now], (today,), today), 0)

    def test_tonight_is_not_given_tomorrows_date(self):
        text = web.only_days("Tonight | Fri 01/01 | Low 37°F\nAlmanac for January 1 | High 39°F", (date(2026, 12, 31),), date(2026, 12, 31))
        self.assertEqual(text, "Tonight | Low 37°F")

    def test_numbers_are_labelled(self):
        self.assertEqual(web._plain_change("136.67 -3.44 (-2.46%)"), "136.67 down 3.44 in value, which is 2.46%")
        self.assertEqual(web._with_unit("high 8° 46°"), "high 8°C (46°F)")

    def test_high_and_low_that_run_together_are_two_figures(self):
        page = web.page_text("https://example.org/", "<h2>Phoenix</h2><p>Tomorrow | High 76°f55°f | 4% Precip. / 0 in, mainly sunny with light winds</p>" + "<p>" + "Forecast for the days ahead in Phoenix, Arizona. " * 9 + "</p>")
        self.assertIn("76°f / 55°f", page["text"])

    def test_figures_must_be_in_the_sources_with_their_unit(self):
        source = "[1] Nvidia\n136.67 down 3.44 in value, which is 2.46%. High 41°F"
        self.assertEqual(webcheck.unsupported("It fell 3.44% to $136.67 [1].", source), ["3.44%"])
        self.assertEqual(webcheck.unsupported("It fell 2.46%, or $3.44, on December 31, 2026 [1].", source), [])
        self.assertEqual(webcheck.unsupported("It was 4.14%.", "2026-12-30: 4.14 | Percent"), [])
        self.assertEqual(webcheck.unsupported("It is on December 23, 2020.", "December 23, 2020", "when is the next full moon"),
                         ["December 23, 2020 (already past)"])
        self.assertEqual(webcheck.unsupported("It is on December 23, 2020.", "December 23, 2020", "when was the full moon"), [])
        self.assertEqual(webcheck.unsupported("A high of 5°C (41°F).", source), [])

    def _written(self, drafts, context):
        shown, asked, left = [], [], iter(drafts)

        def ask(write, more):
            asked.append(more)
            for piece in next(left).split(" "):
                write(piece + " ")
            return "work"
        self.assertEqual(webcheck.checked(ask, shown.append, context, "nvidia stock"), "work")
        return "".join(shown).strip(), asked

    def test_an_answer_that_starts_with_a_wrong_figure_is_written_again_then_trimmed(self):
        source = "136.67 down 3.44 in value"
        text, asked = self._written(["It fell 3.44%. It is at $136.67.", "It is at $136.67. It fell 3.44%."], source)
        self.assertEqual(text, "It is at $136.67.")
        self.assertIn("3.44%", asked[1])
        self.assertEqual(self._written(["It is at $136.67. It fell 3.44%."], source)[0], "It is at $136.67.")  # no second draft
        self.assertEqual(self._written(["Tim Cook. He leads U.S. Apple."], source)[0], "Tim Cook. He leads U.S. Apple.")
        self.assertEqual(self._written(["It fell 9%.", "It fell 8%."], source)[0], webcheck.UNSURE)

    def test_a_page_title_counts_for_its_first_lines(self):
        page = {"title": "Effective Federal Funds Rate", "text": "2026-12-30: 4.14 | Percent\n" + "Notes about data\n" * 60}
        self.assertIn("4.14", web.passages("current federal funds rate", [page], k=1)[0][1])
        self.assertIn("used", web.used_note("iphone price", "used phone " * 9))
        self.assertEqual(web.used_note("iphone price", "new phone, trade-in"), "")


if __name__ == "__main__":
    unittest.main()
