"""A larger answer-checked quiz for E4B vs 12B, reusing bench_12b's server launch. Usage: python3 quiz_12b.py out.json"""
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import bench_12b as b

QUIZ = [
    ("What is 17 multiplied by 23? Answer with just the number.", ["391"]),
    ("A train leaves at 9:47 and arrives at 13:05 the same day. How long is the trip in minutes? Just the number.", ["198"]),
    ("If today is Wednesday, what day of the week is it 100 days from now? Just the day.", ["friday"]),
    ("How many letters 'r' are in the word 'strawberry'? Just the number.", ["3"]),
    ("A shirt costs $40 after a 20% discount. What was the original price? Just the amount.", ["50"]),
    ("Which planet in our solar system has the most moons confirmed as of 2025? Just the name.", ["saturn"]),
    ("Reverse the word 'capybara'. Reply with the reversed word only.", ["arabypac"]),
    ("What is the next number: 2, 6, 12, 20, 30, ? Just the number.", ["42"]),
    ("I save $35 a week. How many whole weeks until I have at least $1,000? Just the number.", ["29"]),
    ("Convert 72 degrees Fahrenheit to Celsius, rounded to one decimal place. Just the number.", ["22.2"]),
    ("Note: 'Call Priya Tuesday about the Q3 budget; Marco owns the slides.' Who owns the slides? Just the name.", ["marco"]),
    ("Email: 'Flight UA 482 departs SFO 6:15am, gate G9, seat 14C.' What is the gate? Just the gate.", ["g9"]),
    ("Alice has twice as many apples as Bob. Together they have 18. How many does Alice have? Just the number.", ["12"]),
    ("How many minutes are in 2.75 hours? Just the number.", ["165"]),
    ("Is 221 a prime number? Answer yes or no, then the factors if not.", ("13", "17")),
    ("A recipe for 4 people uses 300 g of rice. How many grams for 10 people? Just the number.", ["750"]),
    ("What is the capital of Australia? Just the city.", ["canberra"]),
    ("List the odd numbers between 10 and 20, comma-separated.", ["11, 13, 15, 17, 19"]),
    ("A meeting starts at 11:30 PM Monday and lasts 2 hours 45 minutes. On what day and time does it end?", ("2:15", "tuesday")),
    ("In Python, what does len('hello world') return? Just the number.", ["11"]),
]


def check(text, wants):
    """A list: any one counts. A tuple: all are needed."""
    t = text.lower().replace("$", "")
    t = ", ".join(x.strip() for x in t.split(","))
    return all(w in t for w in wants) if isinstance(wants, tuple) else any(w in t for w in wants)


def run(label, model, proj):
    cmd = [str(b.BIN / "llama-server"), "-m", str(model), "--mmproj", str(proj), "--host", "127.0.0.1", "--port",
           str(b.PORT), "-c", "8192", "--jinja", "--reasoning", "off", "--chat-template-kwargs",
           '{"enable_thinking": false}', "-ngl", "99", "--threads", str(max(2, os.cpu_count() - 2)), "--no-webui"]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        while True:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{b.PORT}/health", timeout=2) as r:
                    if r.status == 200:
                        break
            except Exception:
                time.sleep(0.25)
        out = []
        for q, wants in QUIZ:
            r = b.stream([{"role": "user", "content": q}], 96)
            out.append({"q": q[:70], "answer": r["text"].strip()[:160], "correct": check(r["text"], wants)})
        return {"model": label, "correct": sum(x["correct"] for x in out), "total": len(out), "answers": out}
    finally:
        proc.terminate()
        proc.wait(timeout=30)


if __name__ == "__main__":
    res = [run(label, m, p) for label, (m, p) in b.MODELS.items()]
    Path(sys.argv[1]).write_text(json.dumps(res, indent=2))
    print(json.dumps([{k: r[k] for k in ("model", "correct", "total")} for r in res]))
