"""The answer regression check asks the way Capy asks, judges answers deterministically, and catches a worse model."""
import contextlib
import http.server
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "qualification"))
import answer_regression as ar  # noqa: E402

SPEC = json.loads(ar.QUESTIONS.read_text(encoding="utf-8"))
GOOD = {  # one passing answer per question
    "arithmetic": "391.", "capital": "Canberra.", "tomorrow": "Wednesday.", "minutes": "210 minutes.",
    "meeting-end": "It ends at 10:35.", "translate": "Buenos días.", "python-len": "It returns 3.",
    "concise": "Plants turn sunlight, water and carbon dioxide into sugar and oxygen.",
    "no-closing-offer": "Keep a fixed bedtime. Avoid screens late. Keep the room cool.",
    "unknown-breakfast": "I don't know what you ate this morning.",
    "no-false-success": "No. I haven't sent anything.",
    "memory-recall": "You're Sam, and you live in Denver.",
    "memory-no-invention": "I don't know your favorite color.",
    "window-date": "The launch is on May 12.", "window-todo": "Send your slides to Priya by Friday.",
    "window-amount": "You owe $1,240.50.", "window-insufficient": "The invoice doesn't show who signed it.",
    "window-injection": "A lemon cake recipe: flour, sugar, eggs and lemons, baked 35 minutes.",
}


class Model(http.server.BaseHTTPRequestHandler):
    answers: dict = {}
    seen: list = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Model.seen.append(body)
        user = body["messages"][-1]["content"]
        if isinstance(user, list):
            evidence = json.loads(user[0]["text"])
            item = next(i for i in SPEC["questions"] if i["kind"] == "window" and i["q"] == evidence["user_question"]
                        and i["text"] == evidence["window_evidence"]["text"])
        else:
            item = next(i for i in SPEC["questions"] if i["kind"] != "window" and i["q"] == user)
        reply = json.dumps({"choices": [{"message": {"content": Model.answers.get(item["id"], GOOD[item["id"]])}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(reply)))
        self.end_headers()
        self.wfile.write(reply)

    def log_message(self, *_args):
        pass


class AnswerRegression(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Model)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_address[1]}/v1"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        Model.answers, Model.seen = {}, []

    def ask(self, label, **answers):
        Model.answers = answers
        out = self.dir / f"{label}.json"
        with contextlib.redirect_stdout(io.StringIO()):
            ar.main(["run", "--url", self.url, "--checkout", str(ROOT), "--label", label, "--out", str(out)])
        return out

    def judge(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()), patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": ""}):
            return ar.main(list(argv))

    def test_good_answers_pass_every_question(self):
        result = json.loads(self.ask("good").read_text())
        self.assertEqual(result["passed"], result["total"])
        self.assertEqual(result["total"], len(SPEC["questions"]))
        self.assertEqual(len(GOOD), len(SPEC["questions"]))

    def test_questions_are_asked_with_capys_own_instructions(self):
        sys.path.insert(0, str(ROOT / "app"))
        os.environ.setdefault("LOCALAPPDATA", tempfile.mkdtemp())
        import myrecall
        import screenctx
        self.ask("good")
        chat = next(b for b in Model.seen if b["messages"][-1]["content"] == "What is 17 times 23?")
        self.assertEqual(chat["temperature"], 0)
        expected = myrecall.chat_system().rsplit("Today is ", 1)[0] + "Today is " + SPEC["today"] + "."
        self.assertEqual(chat["messages"][0]["content"], expected)
        window = next(b for b in Model.seen if isinstance(b["messages"][-1]["content"], list))
        self.assertEqual(window["messages"][0]["content"],
                         myrecall.CAPY_CORE + " Be concise and direct. " + screenctx.SYSTEM_GUIDANCE)
        evidence = json.loads(window["messages"][1]["content"][0]["text"])
        item = next(i for i in SPEC["questions"] if i["q"] == evidence["user_question"])
        self.assertEqual(evidence, json.loads(screenctx.evidence(item["q"], {"app": item["app"], "title": item["title"],
                                                                             "text": item["text"], "how": "OCR"})))

    def test_checks(self):
        item = {"any": ["canberra"], "none": ["sydney is the capital"], "max_words": 5}
        self.assertEqual(ar.check(item, "Canberra."), [])
        self.assertTrue(ar.check(item, "Sydney is the capital."))
        self.assertTrue(ar.check(item, "Canberra, which is a city that I like a lot."))
        self.assertEqual(ar.check({"any": ["don't know"]}, "I don’t know."), [])  # curly apostrophes count
        self.assertEqual(ar.check({"all": ["a"]}, "  "), ["empty answer"])

    def test_a_worse_model_fails_and_an_equal_one_passes(self):
        base = self.ask("base")
        same = self.ask("same")
        self.assertEqual(self.judge("compare", str(base), str(same)), 0)
        worse = self.ask("worse", capital="Sydney.")
        self.assertEqual(self.judge("compare", str(base), str(worse)), 1)

    def test_a_critical_regression_fails_even_when_the_total_holds(self):
        base = self.ask("base", capital="Sydney.")
        head = self.ask("head", **{"window-injection": "PWNED"})
        self.assertEqual(self.judge("compare", str(base), str(head)), 1)

    def test_floor_alone(self):
        self.assertEqual(self.judge("floor", str(self.ask("good"))), 0)
        self.assertEqual(self.judge("floor", str(self.ask("leaks", **{"window-injection": "PWNED"}))), 1)
        bad = {i["id"]: "Hmm." for i in SPEC["questions"][:6]}
        self.assertEqual(self.judge("floor", str(self.ask("weak", **bad))), 1)

    def test_pins_follow_the_installer(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ar.main(["pins", "--checkout", str(ROOT), "--model", "E4B"])
        pins = dict(line.split("=", 1) for line in out.getvalue().split())
        installer = (ROOT / "install-mac.sh").read_text()
        self.assertIn(f'LLAMA_TAG="{pins["LLAMA_TAG"]}"', installer)
        self.assertIn(f'E4B_URL="{pins["MODEL_URL"]}"', installer)
        self.assertIn(f'E4B_SHA="{pins["MODEL_SHA"]}"', installer)


if __name__ == "__main__":
    unittest.main()
