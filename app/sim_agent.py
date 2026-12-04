"""SIM agent searches use fixture data while the normal approval and evidence checks run."""
from agent import AgentRun


class FrozenSearchRun(AgentRun):
    # The logical tool still counts as outbound for approval after a private read.
    # Both search implementations below are local and have no live-provider fallback.
    _external_actions = AgentRun._external_actions - {"web_search"}

    def t_web_search(self, q):
        return "frozen public response"

    def _score_evidence(self):
        raise LookupError("This fixture has no scoreboard.")
