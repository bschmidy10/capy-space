"""Text snippets: type a trigger like ;sig in any app and Capy types the rest (TextExpander-style)."""
import toolbox

toolbox.register(toolbox.Tool(
    id="snippets", name="Text snippets", summary="Type a short trigger like ;sig and Capy types the rest.",
    # Expansion follows what you type, so nothing needs a shortcut. The switch turns the keyboard watchers off:
    # snippets.toolbox_on() reads it for /api/snippets/triggers (the Mac app) and the Windows helper.
    mac_hotkey="off", win_hotkey="off", page="snippets", order=30,
    commands=(toolbox.Command("snippets.open", "Edit text snippets",
                              ("textexpander", "text expansion", "abbreviation", "autotext", "signature")),),
))
