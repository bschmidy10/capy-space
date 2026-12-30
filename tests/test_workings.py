"""The calculator behind Ask Capy's sums, dates and orderings (app/workings.py)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))
import workings


class Workings(unittest.TestCase):
    def test_results(self):
        for line, result in {
                "time('13:05') - time('9:47')": "3 hours 18 minutes",
                "time('Wed 00:00') + days(100)": "Friday",
                "time('Mon 23:30') + hours(2) + minutes(45)": "Tuesday 2:15 AM",
                "time('22:50') + hours(6) + minutes(35)": "5:25 AM the next day",
                "time('10:15 PM') - time('9:00 PM')": "1 hour 15 minutes",
                "date('2026-11-28') + days(45)": "Tuesday, January 12, 2027",
                "date('2027-05-20') - date('2027-03-03')": "78 days",
                "ceil((1000 - 120) / 35)": "26",
                "$1,249 * 1.0825": "1,352.0425",
                "sum([12.99, 48.50, 7.25])": "68.74",
                "{'12 oz': 5.40/12, '32 oz': 13.44/32}": "12 oz: 0.45; 32 oz: 0.42",
                "order('Tom>Ann', 'Ann>Raj', 'Raj>Lee')": "in order: Tom, Ann, Raj, Lee",
                "(time('13:45') - time('9:15')) / hours(1) * 2.75": "12.375",
                "time('Wed 2026-12-30') + days(2)": "Friday, January 1, 2027",
                "days('2027-01-15') - days(10)": "Tuesday, January 5, 2027",
                "days(date('2027-03-29')) - days(date('2027-01-04'))": "84 days",
                "time('2026-12-30 20:15') - minutes(70)": "Wednesday, December 30, 2026 7:05 PM",
                "order('Leo<Maya', 'Maya<Sam')": "in order: Sam, Maya, Leo",
                "`hours(7) + minutes(45) + hours(8) + minutes(20)`": "16 hours 5 minutes"}.items():
            self.assertEqual(result, workings.work_out(line), line)

    def test_anything_else_is_no_result(self):
        for line in ("", None, "42", "The answer is 42.", "__import__('os').system('true')", "open('x')", "9**9**9",
                     "(1).__class__", "1/0", "days(10**12)", "time('25:99')", "date('soon')", "order('A>B', 'A>C')",
                     "order('A>B', 'B>A')", "order('A>B<C')", "time('1:45') - time('9:15')", "[1, 2]", "{'a': exec('1')}", "round('x')", "1 + 'a'", "(" * 300, "1" * 500):
            self.assertEqual("", workings.work_out(line), line)


if __name__ == "__main__":
    unittest.main()
