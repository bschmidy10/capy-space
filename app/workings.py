"""Exact sums, dates and orderings for Ask Capy. The small chat model picks the calculation, this module does it, and
the model answers with the result. Nothing the model writes is ever run as code: only the few forms below are read."""
from __future__ import annotations

import ast
from datetime import datetime, timedelta
import math
import operator
import re

ASK = ("Don't answer yet. Write one line for a calculator that works out exactly what was asked, and nothing else. It "
       "knows + - * / and ( ), round(), ceil() for whole days, weeks or items needed, date('2026-03-05'), "
       "time('Mon 22:50') or time('22:50') in 24-hour time, days(3), hours(2), minutes(15), and order('A>B', 'B>C') to "
       "sort from facts, where > means before, more, older or taller. Copy every number from the question. Examples:\n"
       "8:15 AM to 1:40 PM: time('13:40') - time('8:15')\n"
       "Parked from 8:15 AM to 1:40 PM at $3 an hour: (time('13:40') - time('8:15')) / hours(1) * 3\n"
       "$50 after 20% off, original price: 50 / (1 - 0.20)\n"
       "2 h 20 min and 45 min: hours(2) + minutes(20) + minutes(45)\n"
       "Weekday 30 days before a Monday: time('Mon 00:00') - days(30)\n"
       "Cheaper, 6 for $4.20 or 15 for $9: {'6 for $4.20': 4.20/6, '15 for $9': 9/15}\n"
       "Kim finished after Lou and before Max: order('Lou>Kim', 'Kim>Max')")
TOKENS = 120
_WEEK = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod}
_BASE = datetime(2001, 1, 1)  # a Monday: stands for "some Monday" when only a weekday or a clock time is known


class Clock(datetime):
    """A clock time on no particular date. `named` when its weekday was given."""
    named = False


class Order(list):
    pass


def _clock(when, named):
    c = Clock(when.year, when.month, when.day, when.hour, when.minute, when.second)
    c.named = named
    return c


def _date(text):
    for form in ("%Y-%m-%d", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(text.strip(), form)
        except ValueError:
            pass
    raise ValueError("date")


def _time(text):
    dated = re.fullmatch(r"\s*(?:[A-Za-z]{3}[a-z]*,?\s+)?(\d{4}-\d\d-\d\d(?: \d\d:\d\d)?)\s*", text)
    if dated:  # "Wed 2026-12-30" or "2026-12-30 20:15": a date after all
        return _date(dated[1])
    m = re.fullmatch(r"\s*(?:([A-Za-z]{3})[a-z]*\s+)?(\d{1,2}):(\d{2})\s*([AaPp][Mm])?\s*", text)
    if not m:
        raise ValueError("time")
    day, hour, minute, half = m[1], int(m[2]), int(m[3]), (m[4] or "").lower()
    if half and 1 <= hour <= 12:
        hour = hour % 12 + (12 if half == "pm" else 0)
    offset = _WEEK.index(day.lower()) if day else 0
    return _clock(_BASE.replace(hour=hour, minute=minute) + timedelta(days=offset), bool(day))


def _order(*facts):
    before, names = {}, []
    for fact in facts:
        chain = [n.strip() for n in re.split("[<>]", fact)]
        if "<" in fact:
            chain.reverse()
        if len(chain) < 2 or ("<" in fact and ">" in fact) or not all(chain):
            raise ValueError("order")
        names += [n for n in chain if n not in names]
        for a, b in zip(chain, chain[1:]):
            before.setdefault(b, set()).add(a)
    out = Order()
    while len(out) < len(names):
        free = [n for n in names if n not in out and before.get(n, set()) <= set(out)]
        if len(free) != 1:  # a tie or a contradiction: the facts don't settle it
            raise ValueError("order")
        out.append(free[0])
    return out


def _number(f):
    def call(*args):
        if not args or not all(type(a) in (int, float) for a in args):
            raise ValueError("number")
        return f(*args)
    return call


_CALLS = {"round": _number(lambda x, n=0: round(x, int(n)) if n else round(x)), "ceil": _number(math.ceil), "floor": _number(math.floor),
          "abs": _number(abs), "min": _number(min), "max": _number(max), "sum": _number(lambda *a: sum(a)),
          "days": _number(lambda n: timedelta(days=n)), "weeks": _number(lambda n: timedelta(weeks=n)),
          "hours": _number(lambda n: timedelta(hours=n)), "minutes": _number(lambda n: timedelta(minutes=n))}
_TEXT_CALLS = {"date": _date, "time": _time, "order": _order}


def _eval(node):
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return node.value
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
        value = _eval(node.operand)
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
        left, right = _eval(node.left), _eval(node.right)
        value = _BIN[type(node.op)](left, right)
        if isinstance(left, Clock) and isinstance(value, datetime):
            value = _clock(value, left.named)
        elif isinstance(right, Clock) and isinstance(value, datetime):
            value = _clock(value, right.named)
        return value
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and not node.keywords and len(node.args) <= 24:
        name = node.func.id
        if name in _TEXT_CALLS:
            if not node.args or not all(isinstance(a, ast.Constant) and isinstance(a.value, str) for a in node.args):
                raise ValueError(name)
            return _TEXT_CALLS[name](*(a.value for a in node.args))
        if name == "days" and len(node.args) == 1:  # days('2027-01-15') or days(date(...)): the date itself
            only = node.args[0]
            if isinstance(only, ast.Constant) and isinstance(only.value, str):
                return _date(only.value)
            value = _eval(only)
            return value if isinstance(value, datetime) else _CALLS[name](value)
        args = node.args[0].elts if len(node.args) == 1 and isinstance(node.args[0], (ast.List, ast.Tuple)) else node.args
        if name in _CALLS:
            return _CALLS[name](*(_eval(a) for a in args))
    raise ValueError("unsupported")


def _span(value):
    if value < timedelta(0):  # nobody asks for a negative stretch of time: the calculation is the wrong way round
        raise ValueError("negative")
    minutes = round(abs(value.total_seconds()) / 60)
    parts = [(minutes // 60, "hour"), (minutes % 60, "minute")]
    if minutes % 1440 == 0 and minutes:
        parts = [(minutes // 1440, "day")]
    text = " ".join(f"{n} {unit}{'' if n == 1 else 's'}" for n, unit in parts if n) or "0 minutes"
    return text


def _text(value):
    if isinstance(value, Order):
        return "in order: " + ", ".join(value)
    if isinstance(value, Clock):
        clock = f"{value:%I:%M %p}".lstrip("0")
        if value.named:
            return f"{value:%A} {clock}" if value.time() != _BASE.time() else f"{value:%A}"
        days = (value.date() - _BASE.date()).days
        return clock + ("" if not days else " the next day" if days == 1 else " the day before" if days == -1 else f", {days:+d} days")
    if isinstance(value, datetime):
        return f"{value:%A, %B} {value.day}, {value.year}" + (" " + f"{value:%I:%M %p}".lstrip("0") if value.hour or value.minute else "")
    if isinstance(value, timedelta):
        return _span(value)
    import launcher
    return launcher._number_text(round(value, 6))


def work_out(line):
    """The result of the line the model wrote, as text, or "" when it isn't one of the forms above."""
    line = (line or "").strip().strip("`").strip().split("\n")[0].strip()
    line = re.sub(r"(?<=\d),(?=\d{3}\b)", "", line.replace("×", "*").replace("−", "-").replace("’", "'"))
    line = re.sub(r"\$(?=\d)", "", line)
    if not line or len(line) > 400:
        return ""
    try:
        body = ast.parse(line, mode="eval").body
        if isinstance(body, ast.Dict):
            if not 0 < len(body.keys) <= 8 or not all(isinstance(k, ast.Constant) and isinstance(k.value, str) for k in body.keys):
                return ""
            return "; ".join(f"{k.value[:40]}: {_text(_eval(v))}" for k, v in zip(body.keys, body.values))
        if isinstance(body, ast.Constant):
            return ""
        return _text(_eval(body))
    except (ValueError, TypeError, ArithmeticError, SyntaxError, RecursionError, MemoryError, AttributeError):
        return ""


def rule(line, result):
    """What the answer gets told."""
    return (f"Capy's calculator worked it out: {line.strip()} gives {result}. That is exact, so don't calculate again. "
            "Answer the question with that result in one or two sentences.")
