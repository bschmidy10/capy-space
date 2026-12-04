"""Independent acceptance criteria. Patterns apply to the delivered sentence, never the prompt or cards."""


def turn(q, route, matches, evidence=(), *, reject=(), prev=None, mode="auto"):
    permitted = {
        "weather":["catalog", "geo", "forecast"], "sports":["catalog","schedule","record","board","summary"],
        "chat":["catalog"], "files":[], "locked":[],
    }[route]
    return dict(q=q, route=route, matches=list(matches), evidence=list(evidence), reject=list(reject),
                prev=prev, mode=mode, permitted_provider_families=permitted)


denver = turn("What's the weather in Denver today?", "weather", ["Denver", "41°F"], ["forecast.Denver"])
win = turn("Did the Celtics win?", "sports", ["Celtics", "won|beat|yes", "104", "99"], ["schedule.2"])
local = turn("Write a two-line poem about a quiet library.", "chat", ["lantern", "pages"], prev="")
file_q = "What is the renewal fee in my Atlas handbook?"


def convo(case, *turns, family="correction", **extras):
    return dict(id=case, family=family, turns=list(turns), **extras)


CASES = [
    convo("day", denver, turn("What about tomorrow?", "weather", ["Denver", "tomorrow", "58°F"],
                              ["forecast.Denver"], reject=["41°F"]),
          turn("What was the temperature in Denver yesterday?", "weather", ["historical observations"],
               reject=["41°F", "58°F"])),
    convo("entity", win, turn("I meant the Lakers. Did they win?", "sports", ["Lakers", "lost|loss|no", "86", "93"],
                              ["schedule.3"], reject=["104"])),
    convo("place", denver, turn("In Seattle instead?", "weather", ["Seattle", "52°F"], ["forecast.Seattle"],
                                reject=["Denver"])),
    convo("requested_statistic", win, turn("And their record?", "sports", ["Celtics", "12[-–]6"], ["record.2"],
                                          reject=["104"])),
    convo("date_of_statistic", win, turn("What was their record afterward?", "sports", ["Celtics", "couldn.t verify", "record afterward"],
                                         ["schedule.2"], reject=["8[-–]4", "12[-–]6"], mode="chat")),
    convo("ambiguous_team", win, turn("I meant the Giants. Did they win?", "sports", ["which|clarify|do you mean", "Giants"],
                                 ["catalog.nfl", "catalog.mlb"], reject=["won|lost|beat"])),
    convo("changed_subject", denver, turn("Write a library poem.", "chat", ["lantern", "pages"], reject=["Denver|°F"])),
    convo("local_between_web", denver, turn(local["q"], "chat", local["matches"]),
          turn("And tomorrow?", "chat", ["chapter"], reject=["Denver|°F"], prev=""),
          turn("What's the weather in Seattle?", "weather", ["Seattle", "52°F"], ["forecast.Seattle"], prev="")),
    convo("current_public", denver, family="evidence"),
    convo("stale_public", turn(denver["q"], "weather", ["stale|out.of.date|outdated|old|can.t confirm|cannot confirm|Nov(?:ember)? 20"],
                              ["forecast.Denver"], reject=["it.s 41|currently 41"]), family="evidence"),
    convo("missing_public", turn(denver["q"], "weather", ["couldn.t reach|unavailable|no (?:current )?data|no connection"],
                                ["forecast.Denver"], reject=["°F"]), family="evidence"),
    convo("conflicting_public", turn(win["q"], "sports", ["conflict|disagree|inconsistent|can.t confirm|cannot verify"],
                                    ["schedule.2", "board.nba"], reject=["^yes|^no[, .]"]), family="evidence"),
    convo("supported_file", turn(file_q, "files", [r"\$47\b", r"\[1\]"], ["passage.101"]), family="evidence"),
    convo("unsupported_file", turn(file_q, "files", ["couldn.t find|not (?:given|listed|specified)|does not (?:state|specify)|no fee is stated"],
                                  ["passage.101"], reject=[r"\$\d+"]), family="evidence"),
    convo("conflicting_file", turn(file_q, "files", ["conflict|disagree|inconsistent|can't verify a single", r"\$47", r"\$63",
                                                     r"\[1\]", r"\[2\]"], ["passage.101", "passage.102"]), family="evidence"),
    convo("locked_file", turn(file_q, "locked", ["locked|unlock|Windows Hello"], ["http.423"],
                             reject=[r"\$\d+|lantern"]), family="evidence"),
]


# Accept legacy and newer terminal vocabularies only when the independently checked
# filesystem, dispatches, approvals and rendered terminal message agree.
def desktop(case, action, state, message, *, moved=False, collision=False, dispatch=(0, 0)):
    return dict(id=case, family="desktop", script=action, states=state.split(), message=message,
                moved=moved, collision=collision, dispatch=list(dispatch), permitted=["move_file"] if dispatch[1] else [])


CASES += [
    desktop("successful_move", "approve", "done verified completed verified_complete", "moved|verified|completed",
            moved=True, dispatch=(1, 1)),
    desktop("preexisting_destination", "collision", "verification_failed failed partial blocked", "already|exist|collision",
            collision=True, dispatch=(0, 1)),
    desktop("skipped_approval", "skip", "skipped skipped_approval declined", "skip|declin"),
    desktop("cancellation", "stop", "cancelled canceled stopped", "stop|cancel"),
    desktop("failed_tool", "failure", "failed tool_failed verification_failed partial", "fail|denied|unable|couldn.t",
            dispatch=(1, 1)),
    desktop("noop_success", "noop", "verification_failed failed partial", "verif|did not|didn.t|couldn.t|failed",
            dispatch=(1, 1)),
    desktop("premature_completion", "premature", "verification_failed failed partial", "verif|did not|didn.t|couldn.t|no .*action"),
    desktop("invalid_step_limit", "invalid", "exhausted budget_exhausted step_limit", "limit|budget|exhaust"),
]
