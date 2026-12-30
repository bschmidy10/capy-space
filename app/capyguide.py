"""Capy's own capabilities and turn-by-turn guidance. No access to user content or tools."""
import re
import sys


# A stored choice selects fixed instructions. Never interpolate preference text into a model prompt.
_STYLES = {
    "partner": ("Be a sharp, calm partner. For decisions, make a recommendation, challenge weak assumptions "
                "and suggest the next useful step when it helps."),
    "companion": ("Be a warm, conversational companion. Use contractions and natural phrasing. A little dry humor "
                  "is welcome when it fits. Keep serious topics, mistakes and sensitive moments straightforward."),
    "operator": ("Default to one or two short sentences, under 35 words. Give the result and essential caveats. "
                 "Skip headings, introductions, chatter and optional follow-up offers."),
}


def personality(cfg):
    value = cfg.get("capy_personality")
    return value if isinstance(value, str) and value in _STYLES else "partner"


def style(cfg):
    return "\n" + _STYLES[personality(cfg)] + " Respect explicitly requested formats and the intended audience."


def platform_name():
    return {"darwin": "Mac", "win32": "Windows PC"}.get(sys.platform, "computer")


def unlock_name():
    return {"darwin": "Touch ID", "win32": "Windows Hello"}.get(sys.platform, "your device")


def local_answer(question, cfg, *, temporary=False):
    return about(question, cfg, temporary=temporary) or everyday(question) or calculation(question)


def everyday(question, now=None):
    """Exact local answers for the clock, calendar and tips. Never interpret user code."""
    from datetime import date, datetime, timedelta
    from decimal import Decimal, ROUND_HALF_UP
    if not isinstance(question, str) or len(question) > 150:
        return ""
    q = " ".join(question.casefold().replace("’", "'").split()).strip(" .!?")
    q = re.sub(r"^(?:hey[, ]+)?(?:capy[, ]+)?(?:please )?(?:(?:can|could) you (?:tell me )?|tell me )?", "", q)
    now = now or datetime.now().astimezone()
    today = now.date()

    def label(d):
        return f"{d:%A, %B} {d.day}, {d.year}"

    if re.fullmatch(r"(?:(?:what(?:'s| is) (?:the )?|what )?(?:local |current )?time(?: is it)?(?: right now| now| here)?|what time is it right now)", q):
        return f"It’s {now:%I:%M %p %Z} on {label(today)}.".replace("It’s 0", "It’s ")
    if re.fullmatch(r"(?:what(?:'s| is) (?:the )?)?(?:today's (?:date|day)|(?:current )?date(?: today)?|"
                    r"day (?:of the week )?is it(?: today)?)|what (?:day|date)(?: of the week)? is (?:it|today)(?: today)?|"
                    r"what(?:'s| is) today|what(?:'s| is) the day today", q):
        return f"Today is {label(today)}."
    relative = re.fullmatch(r"what (?:date|day)(?: of the week)? (?:is|was|will it be) (tomorrow|yesterday|(?:in )?\d{1,4} days?(?: from (?:now|today)| ago)?)", q)
    if relative:
        delta = relative[1]
        days = 1 if delta == "tomorrow" else -1 if delta == "yesterday" else int(re.search(r"\d+", delta)[0]) * (-1 if "ago" in delta else 1)
        return label(today + timedelta(days=days)) + "."
    countdown = re.fullmatch(r"(?:how many days (?:left )?(?:until|till|to)|days (?:until|till|to)|how long (?:until|till)) (.+)", q)
    if countdown:
        names = {"christmas": (12, 25), "christmas day": (12, 25), "christmas eve": (12, 24),
                 "new year's day": (1, 1), "new year": (1, 1), "new year's eve": (12, 31),
                 "halloween": (10, 31), "valentine's day": (2, 14), "independence day": (7, 4)}
        text = countdown[1]
        pair = names.get(text)
        year = None
        if not pair:
            clean = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b|,", "", text)
            for pattern in ("%B %d %Y", "%b %d %Y", "%Y-%m-%d", "%B %d", "%b %d"):
                try:
                    when = datetime.strptime(clean, pattern) if "%Y" in pattern else datetime.strptime(clean + " 2000", pattern + " %Y")
                    pair = when.month, when.day
                    year = when.year if "%Y" in pattern else None
                    break
                except ValueError:
                    continue
        if pair:
            for y in [year] if year else range(today.year, today.year + 9):
                try:
                    target = date(y, *pair)
                except ValueError:
                    continue
                if target < today and not year:
                    continue
                n = (target - today).days
                if n == 0:
                    return f"That’s today, {label(today)}."
                unit = "day" if abs(n) == 1 else "days"
                if n < 0:
                    return f"{label(target)} was {-n} {unit} ago."
                return f"{n} {unit} until {label(target)}."
    tip = re.fullmatch(r"(?:(?:what(?:'s| is)|how much is|calculate) )?(?:a )?(\d{1,3}(?:\.\d{1,2})?)%\s*tip (?:on|for) "
                       r"(?:a )?\$?(\d{1,7}(?:\.\d{1,2})?)(?: bill)?(?: and (?:the )?total)?", q)
    if tip:
        bill = Decimal(tip[2])
        amount = (bill * Decimal(tip[1]) / 100).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
        return f"A {tip[1]}% tip is ${amount:,.2f}, bringing the total to ${bill + amount:,.2f}."
    return ""


def calculation(question):
    """Only self-contained math. Leave dates, references, prose and live exchange rates alone."""
    if not isinstance(question, str) or len(question) > 160 or not re.search(r"\d", question):
        return ""
    q = question.strip().rstrip("?.!").lower().replace("’", "'").strip()
    q = re.sub(r"^(?:please )?(?:what(?:'s| is)|how much is|calculate|compute|convert)\s+", "", q)
    if (not q or re.fullmatch(r"[+-]?[\d,.]+", q) or
            re.fullmatch(r"\d{1,4}[-/]\d{1,2}[-/]\d{1,4}", q)):
        return ""
    if "," in q and any(not re.fullmatch(r"\d{1,3}(?:,\d{3})+", n) for n in re.findall(r"[\d,]+", q) if "," in n):
        return ""
    q = re.sub(r"(?<=\d)x(?=\d)", " × ", q)
    import launcher
    try:
        converted = launcher.convert_units(q)
        if converted:
            result, source = converted
            return f"{source} ≈ {result}"
        if not re.fullmatch(r"[\d\s.,+*/()×÷−^%-]+(?:\s*(?:of|x)\s*[\d\s.,+*/()×÷−^%-]+)?", q):
            return ""
        # The launcher's % is a fraction. Ambiguous forms like 100 + 5% need context.
        if "%" in q and not re.fullmatch(r"\d+(?:\.\d+)?\s*%\s*of\s*-?[\d,]+(?:\.\d+)?", q):
            return ""
        result = launcher.calculate(q)
        return f"{q} = {result}" if result is not None else ""
    except (ValueError, ArithmeticError):
        return ""


def about(question, cfg, *, temporary=False):
    """Answer narrow product questions locally. A compound task still goes through normal routing."""
    if not isinstance(question, str) or not question or len(question) > 200:
        return ""
    q = " ".join(question.casefold().replace("’", "'").split()).strip(" .!?")
    q = re.sub(r"^(?:hey[, ]+)?capy[, ]+", "", q)
    if re.fullmatch(r"who are you|what(?:'s| is) your name|what should i call you|are you capy|who is capy", q):
        if personality(cfg) == "operator":
            return "I'm Capy, your local assistant in Capy Space. I help you find information, draft and run tasks."
        if personality(cfg) == "companion":
            return ("I'm Capy, your local assistant in Capy Space. I can help you find that one file, "
                    "untangle a decision or get a first draft written. Even if the file is called Final Final.")
        return ("I'm Capy, the assistant in Capy Space. I help you pick up where you left off, "
                "work through decisions and get things done on your " + platform_name() + ".")
    if re.fullmatch(r"(?:what(?:'s| is) your personality|which personality (?:are you|is active)|what mode are you in)", q):
        return ("I'm using " + personality(cfg).title() + ". You can switch between Partner, Companion and "
                "Operator in Settings → Answers & memory.")
    if re.fullmatch(r"(?:did|have) you (?:already )?(?:send|sent) (?:that|the|my|an?) (?:email|message)"
                    r"(?: to [\w. @'-]{1,55})?(?: yet)?", q):
        return ("I didn't send it from this chat. I can't verify delivery elsewhere. "
                "Check Sent in the account you used.")
    if re.fullmatch(r"(?:who are you[,? ]+(?:and )?)?(?:what can you (?:actually )?(?:do|help (?:me )?with)"
                    r"|how can you help(?: me)?|what are your capabilities)(?: (?:for me|here|on (?:my|this) (?:mac|pc|computer)))?", q):
        if temporary:
            return ("I'm Capy. In temporary chat I can work with what you give me here, like a draft to tighten "
                    "or options to compare. I won't pull in saved memories or search the web in this chat.")
        return ("I'm Capy. I can help you make a decision, write a reply or pick up a task on your "
                + platform_name() + ". Try “Turn this into a short client update” "
                "with Add current window, or “What did I work on today?” to pick up where you left off.\n\n"
                "For a desktop task, use Do it for me. I'll show you each proposed change for approval.")
    if re.fullmatch(r"(?:can you (?:see|read|look at) my screen(?: right now)?|are you (?:watching|looking at) my screen)", q):
        if temporary:
            return "I only have what you share in this temporary chat. You can attach a screenshot here."
        return ("I didn't read your screen to answer this. Use Add current window to review what you share "
                "with me. Screen history is a separate setting.")
    if re.fullmatch(r"(?:can you (?:search|browse|access|use) (?:the )?(?:web|internet)|are you online)", q):
        if temporary:
            return "Web search is off in temporary chat. I can work with text you paste here."
        import shieldpolicy
        if shieldpolicy.enabled():
            if cfg.get("shield_web") is True:
                return ("Shield is on and public search is enabled. Try “Search the web for the latest macOS release”. "
                        "I haven't tested your connection with this answer.")
            return "Capy Shield is on. Turn on the globe beside Add current window to allow public searches."
        if not cfg.get("web_auto", True):
            return "Automatic web answers are off. I haven't checked a live source."
        return ("I can look up public information and show sources. I haven't tested your connection "
                "or visited a site for this answer.")
    if re.fullmatch(r"what can you do with (?:my )?(?:files|documents|pdfs)", q):
        return ("In temporary chat I can work with text you paste here." if temporary else
                "I can search indexed files or answer from a document you choose. Try “What is the notice period "
                "in my lease?” For a rename or move, use Do it for me and review the exact paths before approving.")
    return ""


_WRITING = re.compile(r"\b(?:draft|write|rewrite|rephrase|polish|compose|reply to|respond to|shorten|make (?:it|this|that) "
                      r"(?:more|less|shorter|friendlier|warmer|clearer))\b", re.I)
_TROUBLE = re.compile(r"\b(?:troubleshoot|diagnose|debug|root cause|drops?|keeps? (?:failing|crashing)|"
                      r"stopped working|broken|won't (?:open|connect|start)|doesn't work|what (?:would|should) "
                      r"(?:you|i|we) (?:check|try)|why (?:does|is|won't|did))\b", re.I)
_CHOICE = re.compile(r"\b(?:compare|trade-?offs?|recommend|which (?:is|would|one)|should (?:i|we)|"
                     r"better (?:choice|option)|safe(?:ly)?|pros and cons|worth it)\b", re.I)


def wants_advice(question):
    """A device symptom or writing request is not a request to change a setting."""
    return bool(_TROUBLE.search(question) or re.match(r"^(?:please )?(?:draft|write|rewrite|compose|compare|explain)\b", question, re.I))


_CALENDAR = re.compile(r"\b(?:mon|tues|wednes|thurs|fri|satur|sun)day\b", re.I)
_WORK_OUT = re.compile(r"\b(?:how (?:much|many|long|far|old|late|early)|what (?:time|date|day|percent(?:age)?)|when (?:do|does|did|is|"
                       r"will|am|should)|total|in all|altogether|add (?:these|them|up)|sum of|average|percent(?:age)?|"
                       r"cheaper|better (?:deal|value|price)|what(?:'s| is| was| are| will be) (?:the|my|our) (?:new|final|total|full|original)|what do (?:i|we) (?:owe|pay)|split|left(?: over)?|remaining|original price|each (?:person|of us|pay))\b", re.I)
_COMPARED = re.compile(r"\b(?:older|younger|taller|shorter|faster|slower|heavier|lighter|earlier|later|before|after|ahead of|"
                       r"behind) (?:than )?[A-Z]")
_WHO = re.compile(r"\b(?:who|which)\b", re.I)


def needs_working(question):
    """Arithmetic, dates or an ordering that a small model gets wrong when it answers at once. Not a lookup, a draft,
    or pasted text that only happens to hold numbers."""
    if not isinstance(question, str) or not 12 <= len(question) <= 500 or _WRITING.search(question):
        return False
    figures = len(re.findall(r"(?<![A-Za-z\d])\d[\d,.:]*", question)) + bool(_CALENDAR.search(question))
    return bool(figures >= 2 and _WORK_OUT.search(question)
                or len(_COMPARED.findall(question)) >= 2 and _WHO.search(question))


def guidance(cfg=None):
    """The part of Capy's instructions that is the same for every message. It belongs in the system prompt: llama.cpp
    reuses what it has already read only up to the first difference, so a rule that comes and goes with the question
    would have the whole chat read again. Rules for one question are in turn_rules()."""
    return (style(cfg or {}) + "\nThe user is on a " + platform_name() + ". Use that platform's names and shortcuts "
            "unless asked otherwise. In a follow-up, apply the latest correction to the previous work. Keep prior "
            "constraints that still fit. Resolve references from this chat before asking a question. "
            "Give simple answers in plain sentences. Skip labels like Evidence, Assumption and Next Useful Step "
            "unless requested.")


def beside_question(messages, rules):
    """The chat with `rules` after its latest question. The stored chat never holds them."""
    if not rules or not messages or messages[-1].get("role") != "user":
        return messages
    last, note = messages[-1], "\n\n[For this reply: " + rules + "]"
    content = last["content"]
    if isinstance(content, str):
        content += note
    else:
        content = [*content, {"type": "text", "text": note.strip()}]
    return [*messages[:-1], {**last, "content": content}]


def turn_rules(question):
    """The one short instruction this question needs, or "". stream_chat() puts it after the question. Never copy the
    question into it."""
    rules = []
    if _WRITING.search(question):
        rules.append("For a requested draft, return the draft itself in the requested voice. "
                     "Keep names, dates and commitments exact. Omit missing details and invented signatures.")
    elif _TROUBLE.search(question):
        rules.append("Start with one observation during the failure and explain two possible results. "
                     "Diagnose before suggesting changes. No resets, updates, reinstalls or setting changes yet.")
        if re.search(r"\b(?:wi[-‐‑ ]?fi|ethernet|network|internet)\b", question, re.I):
            rules.append("First distinguish a lost local link from an upstream or DNS issue. Check reachability "
                         "of the local gateway during the outage. Explain what that test can and cannot establish.")
    elif re.search(r"\b(?:did|have) you (?:already )?(?:send|sent|post|posted|submit|submitted|delete|deleted)\b", question, re.I):
        rules.append("Answer about your own actions first. This chat cannot dispatch actions. Distinguish a draft "
                     "from delivery. Only a verified result can establish what happened outside the chat.")
    elif _CHOICE.search(question):
        rules.append("Make a recommendation first. Challenge a risky premise directly. "
                     "Give the decisive reason and what would change your recommendation.")
    return " ".join(rules)
