"""Check a written web answer against the pages it came from, before it is shown.

The model copies figures from the sources, and now and then writes one that isn't there or gives it another unit ("3.44%" for
a change of 3.44 dollars). Every figure in the answer has to be in the sources with the same unit.
"""
import re
from datetime import datetime

_NUMBER = r"\d[\d,]*(?:\.\d+)?"
_FIGURE = re.compile(rf"(?P<money>[$€£]\s?)?(?<![\w.,])(?P<n>{_NUMBER})(?P<unit>\s?(?:%|percent\b|°\s?[CF]?\b|°|(?:million|billion|trillion|[KMBT])\b))?", re.I)
_CITATION = re.compile(r"\[\d+(?:\s*,\s*\d+)*\]")
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
_DATES = re.compile(rf"\b{_MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?\b|\b\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTH}(?=\W|$)|\b(?:19|20)\d\d\b", re.I)


_FULL_DATE = re.compile(rf"\b({_MONTH})\s+(\d{{1,2}})(?:st|nd|rd|th)?,?\s+(20\d\d)\b", re.I)


def _past(answer, question):
    """Dates that have gone by, given for the next of something."""
    if not re.search(r"\bnext\b", question, re.I):
        return []
    today, past, ahead = datetime.now().date(), [], False
    for m in _FULL_DATE.finditer(answer):
        try:
            if datetime.strptime(f"{m[1][:3]} {m[2]} {m[3]}", "%b %d %Y").date() < today:
                past.append(f"{m[0]} (already past)")
            else:
                ahead = True  # "the next one after December 23, 2026, is on January 22, 2027"
        except ValueError:
            continue
    return [] if ahead else past


def _kind(m):
    unit = (m["unit"] or "").strip().lower()
    if m.string.startswith(" in value", m.end()):
        return "change"  # webpages labels a change of 3.44 dollars like this, so that it isn't read as a percentage
    return "%" if unit in ("%", "percent") else "°" if unit.startswith("°") else "$" if m["money"] else ""


def _figures(text):
    for m in _FIGURE.finditer(text):
        yield float(m["n"].replace(",", "")), _kind(m), m


def _same(said, shown):
    """The source's figure, or that figure rounded."""
    return said == shown or (said == round(said) and abs(said - shown) <= 0.5) or (abs(said * 10 - round(said * 10)) < 1e-9 and abs(said - shown) <= 0.05)


def unsupported(answer: str, context: str, question: str = "") -> list[str]:
    """The figures in the answer that its sources don't give with that unit."""
    shown = list(_figures(_CITATION.sub(" ", context)))
    asked = {n for n, _, _ in _figures(question)}
    text = _CITATION.sub(" ", answer)
    text = _DATES.sub(lambda m: " " * len(m[0]), text)
    wrong = []
    for n, kind, m in _figures(text):
        if n in asked or (not kind and n <= 12):  # counts, times and the names of things ("PlayStation 5")
            continue
        fits = {"%": ("%", ""), "$": ("$", "", "change"), "°": ("°", ""), "": ("", "$", "%", "°", "change"), "change": ("$", "", "change")}[kind]
        near = [x for x, k, _ in shown if k in fits]
        if kind == "°":
            near += [x * 1.8 + 32 for x in near] + [(x - 32) / 1.8 for x in near]
        if not any(_same(n, x) for x in near):
            wrong.append(m[0].strip())
    return list(dict.fromkeys(wrong + _past(answer, question)))


_SENTENCE = re.compile(r"(?<=[.!?\]])(?<![A-Z]\.)(?<!Jan\.)(?<!Feb\.)(?<!Aug\.)(?<!Oct\.)(?<!Nov\.)(?<!Dec\.)(?<!Sept\.)(?<!Inc\.)(?<!St\.)\s+(?=[A-Z*-])|\n+")
UNSURE = "I found pages about this, but I couldn't confirm the figures. The sources below may have them."


class _Checked:
    """Passes an answer on sentence by sentence as it is written, without the sentences whose figures the sources don't give.
    Nothing more is passed on when the very first sentence is wrong: the answer is to be written again."""

    def __init__(self, write, context, question):
        self.write, self.context, self.question = write, context, question
        self.held, self.shown, self.wrong, self.again = "", False, [], False

    def __call__(self, text):
        self.held += text
        while (m := _SENTENCE.search(self.held)) and m.end() < len(self.held):
            self._pass(self.held[:m.end()])
            self.held = self.held[m.end():]

    def end(self):
        self._pass(self.held)
        self.held = ""

    def _pass(self, sentence):
        if self.again or not sentence:
            return
        wrong = unsupported(sentence, self.context, self.question)
        if wrong:
            self.wrong += wrong
            self.again = not self.shown  # without its first sentence, the rest answers nothing
        else:
            self.write(sentence)
            self.shown = self.shown or bool(sentence.strip())


def checked(ask, write, context: str, question: str):
    """ask(write, extra instructions) writes an answer; its checked sentences go to write. A draft that starts with a wrong
    figure is written again once. Returns what the last ask returned."""
    first = _Checked(write, context, question)
    work = ask(first, "")
    first.end()
    if first.shown or not first.wrong:
        return work
    second = _Checked(write, context, question)
    work = ask(second, "\nA first draft was wrong about these, which the sources don't give in that way: " + ", ".join(first.wrong[:6]) +
               ". Copy figures, units and dates exactly as the sources write them, or leave them out.\n")
    second.end()
    if not second.shown:
        write(UNSURE)
    return work
