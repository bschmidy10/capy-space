"""Snapshot the existing synthetic qualification corpora against the actual Python detectors."""
import importlib.util
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path[:0] = [str(ROOT / "app"), str(ROOT)]
import shieldredaction as sr
from qualification.shield_e2e_fresh.fixtures import text_cases

def cases():
    for name, _, markup in json.loads((ROOT/"qualification/pii_benchmark/fixtures.json").read_text(encoding="utf-8")):
        yield "pii/"+name,re.sub(r"\{!?[^|{}]+\|([^{}]+)\}",r"\1",markup)
    for name,text,_ in text_cases():
        yield "fresh/"+name,text
    spec = importlib.util.spec_from_file_location("holdouts", ROOT/"tests/test_shield_text_identifiers.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for i,(text,_) in enumerate(module.HOLDOUTS): yield f"typed/{i}",text
    for i,text in enumerate([
        "🪐 SSN 123-45-6789 / 000-44-5555 / 666-11-1111 / 911-22-3333; year 2027.",
        "🦦١٢٣-٤٥-٦٧٨٩ and ³123-45-6789; ١٠.٠.٠.٨. Version: ١٠.٠.٠.٨.",
        "Public https://docs.example.org/help?q=synthetic#note, private file:///Users/Fixture/x, \\\\host\\share.",
        "http://100.64.0.1/path http://100.63.255.255/path?x http://198.18.0.1/q https://8.8.8.8/q#x",
        "http://[::ffff:8.8.8.8]/public?q http://[::ffff:192.168.1.1]/name http://[vF.example]/x#y",
        "https://x＠fixture.example.org/home https://bad[host]/x https://[not-an-ip.example]/path",
        "http://u:p@public.example.org/x https://fixture.internal./x https://PUBLIC.Example.org/x;!",
        "Full name: 💫 Bad. Name: Élia O’Quill; Contact name: Luna J.\nMerrow. Postal address: 501-b Blue Lane.",
        "Email: ARI plus Moss at archive dash blue dot example. Look at example dot com.",
        "🧭 Phone +44 (20) 7946 0958 / 1 202-555-0108; +١٢ (٣٤) ٥٦٧ ٨٩٠١; v1.2.3.4 and host 255.0.2.8.",
        "Access token: Capy Space / CAPY HERE; pass phrase: ••••; password:\npassvalue.",
        "DE89 3704 0044 0532 0130 00; invalid DE89 3704 0044 0532 0130 01. 4111-1111-1111-1111.",
        "sk-proj-"+"a"*23+" ghp_"+"b"*30+" github_pat_"+"c"*40+" AKIA"+"Z"*16+" xoxb-"+"d"*10,
        "AIza"+"A"*35+" glpat-"+"E"*20+" eyJ"+"A"*10+".eyJ"+"B"*10+"."+"C"*10,
        "A"*71+"𐐀@例.试 Ⅷ²@域.例; foo_password=public and pwd:[redacted]!",
        "Full name:\r\nAda de\r\nFrost. She lives at 416 North\u00a0Cedar Lane; build number 10.4.5.6.",
        "version\n1.2.3.4 / file://invalid.example/path?q=1 / Capy Space! Capy Here?",
        "API_KEY: Z\u0301雪🪐, protected https://public.example/é#🪐 END",
    ]): yield f"edge/{i}",text

def vectors():
    for name,text in cases():
        spans = [(a,b) for a,b,_ in sr.redact.find(text)]
        spans.extend(sr._patterns(text))
        yield dict(case=name,text=text,spans=sorted(spans),expected=sr._mask(text,spans))

if __name__=="__main__":
    path=Path(__file__).with_name("full_text_corpus.json")
    records=list(vectors())
    output="[\n"+",\n".join("  "+json.dumps(row,ensure_ascii=False) for row in records)+"\n]\n"
    if "--check" in sys.argv:
        assert output==path.read_text(encoding="utf-8"), "Python detector/corpus drift"
    else:
        path.write_text(output,encoding="utf-8",newline="\n")
    print(len(records),"synthetic corpus cases;",sum(len(r['spans']) for r in records),"reference spans")
