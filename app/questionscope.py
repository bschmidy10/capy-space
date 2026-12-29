"""Whether a question that says "lease", "taxes" or "volume" is about your files or this computer, or just about the topic.

"What does my lease say about pets?" needs your files; "What is a W-2?" doesn't. "Turn the volume down" is a setting;
"What's the volume of a sphere?" isn't. The Ask Capy page uses the same rules (app/web/hub-routing.js): change both.
tests/test_question_scope.py asks both the same questions.
"""
import re

DOC_THEIRS = re.compile(
    r"\b(my|our|mine|ours|we|this|that|these|those|attached|saved|indexed)\b|\baccording to\b|"
    r"\bi (have|had|saved|got|signed|paid|sent|wrote|received|downloaded)\b|\.(pdf|docx?|xlsx?|pptx?|txt|md|csv)\b|"
    r"\bthe (?!best|difference|purpose|point|average|typical|usual|standard|meaning)(\w+ ){0,2}(files?|documents?|docs?|pdfs?|notes|lease|contract|polic(y|ies)|"
    r"manual|invoices?|receipts?|statements?|resume|cv|warrant(y|ies)|agreement|reports?|letters?|bills?|insurance|tax(es)?|handbook|"
    r"spreadsheets?|presentations?|slides|itinerar(y|ies)|bookings?|reservations?|quotes?|estimates?|paperwork|terms|guide|release notes)\b")
DOC_GENERAL = re.compile(
    r"^(what('?s| is| are)|explain|define) (an? |some |good |(the )?(best|difference|purpose|point|average|typical|usual|standard|meaning)\b)|"
    r"^what('?s| is| are) (\w+[ -]){0,2}[\w-]+\s*\??$|"
    r"^how (do|can|should|would) (i|you|people|someone)\b|^how to\b|^how (do|does) (\w+ ){1,3}work\b|^how (much|long) (do|does)\b|"
    r"\b(do|would|will) i need\b|\bshould i\b|"
    r"^(can|could|would|will) you (please )?(help me )?(write|draft|compose|create|make|generate|design)\b")
DEVICE_ASK = re.compile(
    r"^(what|what's|whats|which|who|when|where|why|how|does|do|did|is|are|was|were|has|have|should)\b")
DEVICE_THIS = re.compile(
    r"\b(my|this|the) ((mac|pc|computer|laptop|screen|display)('?s)? )?(brightness|volume|sound|dark mode|light mode|bluetooth|wi-?fi|"
    r"night (light|shift)|do not disturb|wallpaper|notifications?|screen|battery|power|performance|startup apps|default|text|background|webcam|camera)\b|"
    r"\bhow (do|can|would|should) i (\w+ )?(turn|switch|change|adjust|set|enable|disable|increase|decrease|lower|raise|reduce|connect|pair|make|dim|mute|unmute|uninstall|blur|stop|hide|save|get)\b|"
    r"\b(on|off|enabled|disabled|muted|connected)\s*\??$|\bsettings?\b|\btoo (bright|dim|loud|quiet|small)\b")
DEVICE_OTHER = re.compile(
    r"\b(volume|brightness|battery|battery life|screen|camera) (of|in|for|on) (?!my\b|this\b|the (screen|display|speakers?|mac|pc|computer|laptop|music|sound)\b)|"
    r"\b(car|truck|bike|scooter|phone|iphone|watch|tesla) battery\b|\b(un)?mute (someone|somebody|people|him|her|them|an? )")
LOOK_BACK = re.compile(
    r"\b(i|my|me|we|our|us|that|those|saw|read|watched|earlier|yesterday|ago|last|screen|opened|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b|"
    r"\bwhat was the (name|title|link|url|website|site|page|article|video|email|message|error|address|phone number|number|code|price|total|cost)\b")


def about_files(question: str) -> bool:
    s = question.lower().strip()
    return not DOC_GENERAL.search(s) or bool(DOC_THEIRS.search(s))


def about_device(question: str) -> bool:
    s = question.lower().strip()
    return not DEVICE_OTHER.search(s) and (not DEVICE_ASK.search(s) or bool(DEVICE_THIS.search(s)))


def looks_back(question: str) -> bool:
    """False for "what was the first computer?": a fact, not something you saw."""
    s = question.lower().strip()
    return not re.search(r"\bwhat was\b", s) or bool(LOOK_BACK.search(s))
