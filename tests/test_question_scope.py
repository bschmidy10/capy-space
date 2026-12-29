"""Which everyday questions go to your files, this computer's settings or your history, and which are just questions.

The Ask Capy page (app/web/hub-routing.js) and the server (app/questionscope.py) each have the rules, so both answer
the same table here."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))

import myrecall as mr  # noqa: E402
import questionscope  # noqa: E402

FILES = ["What did the lease say about pets?", "When does my lease end?", "What does this contract say about pets?",
         "What invoices from Acme are overdue?", "How much is rent according to the lease?", "Summarize my notes",
         "How do I cancel my insurance policy?"]
SETTINGS = ["turn on dark mode", "is my bluetooth on", "is wifi on?", "what's the volume?", "how do I turn off night light",
            "how do I turn on do not disturb", "the screen is too bright", "can you turn on dark mode?"]
HISTORY = ["What was the name of that restaurant I saw", "What was the price of the jacket?", "What did I see yesterday?"]
GENERAL = ["What is a W-2?", "What is a contract?", "How do I write a resume for a nurse?", "How do taxes work for freelancers?",
           "What are some good quotes about love?", "What documents do I need for a passport?",
           "Can you write a report on whales?", "What's the volume of a sphere with radius 3?",
           "How does Bluetooth work?", "What's the difference between bluetooth and wifi?", "Is dark mode better for your eyes?",
           "What was the first computer?", "What was World War 1 about?", "What do you call a baby goat?"]
TABLE = [(q, "files", "askfiles") for q in FILES] + [(q, "settings", "settings") for q in SETTINGS] + \
        [(q, "recall", "recall") for q in HISTORY] + [(q, None, "chat") for q in GENERAL]
PRIVATE = ("files", "settings", "recall", "meeting")

SHOWN = r"""
const fs = require("node:fs"), vm = require("node:vm"), path = require("node:path");
const read = name => fs.readFileSync(path.join(process.argv[1], name), "utf8").replace(/\r\n/g, "\n");
const kinds = [];
const context = vm.createContext({T: s => s, document: {addEventListener() {}}, addEventListener() {}, settingsHere: () => true,
  thinking: () => "", hub: {chat: []}, meetingRoute: () => null, AbortController,
  finishAnswer() {}, appendChatTurn: (_user, reply) => kinds.push(reply.privateContext)});
let source = read("hub-routing.js");
source = source.slice(0, source.indexOf("async function handle(")) + source.slice(source.indexOf("async function handle("))
  .replace("const msg = { role:", "report(kind); return; const msg = { role:");
context.report = kind => kinds.push(kind);
source = source.slice(0, source.indexOf("\n}\n", source.indexOf("async function handle(")) + 3);
vm.runInContext(source, context);
(async () => {
  for (const [question, hint] of JSON.parse(process.argv[2])) {
    context.question = question; context.shown = hint ? {hint: {app: "Preview", title: "Lease.pdf"}} : null;
    await vm.runInContext("handle(question, 'auto', false, null, null, shown)", context);
  }
  process.stdout.write(JSON.stringify(kinds));
})();
"""


class QuestionScope(unittest.TestCase):
    def test_server_routes(self):
        with patch.object(mr, "IS_WINDOWS", False), patch.object(mr.sys, "platform", "darwin"):
            for question, expected, _ in TABLE:
                with self.subTest(question=question):
                    got = mr.quick_route(question, allow_web=False)
                    if expected:
                        self.assertEqual(got, expected)
                    else:
                        self.assertNotIn(got, PRIVATE)
                        self.assertIsNone(mr.quick_private_route(question))

    def test_ask_capy_routes(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is required for the Ask Capy routes")
        fixture = Path(__file__).parent / "agent_pilot_fixtures" / "hub.cjs"
        run = subprocess.run([node, str(fixture), str(ROOT / "app" / "web")],
                             input=json.dumps({"routeQuestions": [row[0] for row in TABLE]}) + "\n",
                             capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        for (question, _, expected), got in zip(TABLE, json.loads(run.stdout)["routes"], strict=True):
            with self.subTest(question=question):
                self.assertEqual(got, expected)

    def test_the_shown_window_answers_for_this_document(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node is required for the Ask Capy routes")
        cases = [("Summarize this document", True, "chat"), ("List the key dates in this document", True, "chat"),
                 ("Explain this report", True, "chat"), ("What’s on my screen?", True, "chat"),
                 ("Summarize this document", False, "askfiles"), ("When does my lease end?", True, "askfiles"),
                 ("What was on my screen yesterday?", True, "recall"), ("Where is the lease file?", True, "files")]
        run = subprocess.run([node, "-e", SHOWN, str(ROOT / "app" / "web"), json.dumps([c[:2] for c in cases])],
                             capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(run.returncode, 0, run.stderr)
        for (question, hint, expected), got in zip(cases, json.loads(run.stdout), strict=True):
            with self.subTest(question=question, hint=hint):
                self.assertEqual(got, expected)

    def test_what_a_private_question_says_still_keeps_it_private(self):
        for question in ("What is in my contract?", "How much tax did we pay?", "Explain the lease terms", "Summarize budget.xlsx"):
            self.assertTrue(questionscope.about_files(question), question)


if __name__ == "__main__":
    unittest.main()
