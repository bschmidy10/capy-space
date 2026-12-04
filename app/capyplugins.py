"""Built-in public worksheets. Each choice maps to one complete, reviewed user message."""
from dataclasses import dataclass

import capyshield


@dataclass(frozen=True)
class Request:
    id: str
    label: str
    prompt: str


@dataclass(frozen=True)
class Plugin:
    id: str
    label: str
    description: str
    requests: tuple[Request, ...]


PLUGINS = (
    Plugin("decision-review", "Decision review", "Choose a format for reviewing competing options.", (
        Request("brief", "One-page decision brief",
                "Create a one-page decision brief template for an individual reviewer. Include the decision, "
                "deadline, alternatives, weighted criteria, evidence, uncertainty, and a review date. "
                "Show how to fill one criterion using a fictional choice between two meeting formats."),
        Request("workshop", "Facilitated team workshop",
                "Design a 30-minute workshop for choosing between alternatives. Give timed activities, "
                "a silent scoring sheet, a way to record dissent, and a decision log with an owner and "
                "review date. Use a fictional meeting-format decision to illustrate one scoring disagreement."),
        Request("checklist", *capyshield.public_library_entry("decision")),
    )),
    Plugin("data-reconciliation", "Data reconciliation", "Prepare a worksheet for comparing two datasets.", (
        Request("counts", "Row-count reconciliation",
                "Create a reconciliation worksheet for two fictional event tables. Include table grain, "
                "unique keys, counts by date, duplicate keys, missing rows on each side, and acceptance "
                "criteria. Give a three-row example that catches a duplicate hidden by equal total counts."),
        Request("amounts", "Amount reconciliation",
                "Create an amount reconciliation worksheet for two fictional order exports. Include currency, "
                "units, rounding, refunds, joins, signed differences and an unexplained residual. "
                "Work through one invented order where line-level and order-level rounding differ."),
    )),
    Plugin("quote-compare", "Compare two quotes", "Request a public vendor quote checklist.", (
        Request("checklist", "Vendor quote checklist",
                "Give a short checklist for comparing two vendor quotes. Cover scope, total price and "
                "currency, exclusions, delivery dates, payment terms, and warranty. Explain how to flag "
                "missing terms, ambiguous units, and conditional prices. Use no real vendor or buyer."),
    )),
)

LOCAL_PLUGINS = (
    ("quote-compare", "Compare two quotes", "Compare selected quote files on this device with source citations."),
    ("sports-scores", "Sports Scores", "View saved games and choose the leagues to follow."),
)


def request_text(plugin_id, request_id):
    if type(plugin_id) is str and type(request_id) is str:
        for plugin in PLUGINS:
            if plugin.id == plugin_id:
                for request in plugin.requests:
                    if request.id == request_id:
                        return request.prompt
    raise ValueError("Choose a listed plugin and one of its requests.")


def dispatch(action, body, ctx):
    capyshield.require_unlocked(ctx)
    if action == "status":
        capyshield.check_fields(body)
        protection = capyshield.protection_status(ctx)
        catalog = [
            {"id": plugin.id, "label": plugin.label, "description": plugin.description,
             "requests": [{"id": r.id, "label": r.label, "request": r.prompt} for r in plugin.requests]}
            for plugin in PLUGINS
        ]
        local = [{"id": key, "label": label, "description": desc} for key, label, desc in LOCAL_PLUGINS]
        return {"plugins": catalog, "local_plugins": local, "providers": capyshield.provider_catalog(hosted_only=True),
                "protection": protection, "shield_enabled": protection["enabled"]}
    if action == "quote-compare":
        import quotecompare
        return quotecompare.compare(body, ctx)
    if action in ("sports-status", "sports-games", "sports-settings"):
        return _sports(action, body)
    return capyshield.provider_action(action, body, ctx, plugins=True)


def _sports(action, body):
    import scorefeed

    if action == "sports-settings":
        capyshield.check_fields(body, ("leagues",))
        return scorefeed.configure(body["leagues"])
    capyshield.check_fields(body)
    return scorefeed.status() if action == "sports-status" else scorefeed.snapshot()
