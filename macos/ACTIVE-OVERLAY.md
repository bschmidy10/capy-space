# Active Overlay on the Mac: design

The Active Overlay is a small Capy that follows the pointer. Its shortcut (or a click on the Capy) opens a panel about
the window under the pointer: **Ask** answers from the control at that point and a picture of that window, and
**Do it** runs one approved Accessibility operation there. On Windows it is a helper process
(`app/activeoverlay.py`, Tk and Win32). On the Mac the menu-bar app is the companion
(`Sources/CapySpace/ActiveCompanion.swift`), and the server half is shared (`app/myrecall.py` routes,
`app/activemode.MacCompanion`, `app/activecontext_mac.py`, `app/agent_mac.py`).

## What matches Windows

| Behaviour | Windows (`activeoverlay.py`) | Mac |
| --- | --- | --- |
| Turn on | Settings › Window mode › Active Overlay | same |
| Open the panel | Capy shortcut, click on the Capy, `capy:` launch, wake word | ⌥Space (or `mac_hotkey`), click, and `hubmac.toggle_hub` / `companion_command` for server callers |
| Target | point + HWND + pid, checked again before each send (`prepare`) | point + CGWindow number + pid, checked again before Ask, Do it, Approve and Answer |
| Agent steps | Approve only a described step; a question takes a typed answer; Skip; Stop | same rules, in `CapyCore/CompanionStep.swift` (unit-tested) |
| Locked | panel says locked | panel offers Touch ID |
| Kept out of screenshots | `WDA_EXCLUDEFROMCAPTURE` | `sharingType = .none` |

## Energy

The Windows helper redraws on a 32 ms tick. The Mac companion should cost nothing while the pointer is still:

- **Event-driven following.** The Capy moves on mouse-moved and drag events (an `NSEvent` global monitor for the
  pointer, which needs no permission, plus a local one for Capy's own windows). No timer runs while the pointer is
  still; one short one-shot timer re-places the Capy when a hold-for-click ends.
- **Window lookup only at rest.** `CGWindowListCopyWindowInfo` walks every window, so it runs once the pointer has
  rested for 120 ms (and on open), not on every move (`CapyCore/CompanionPointer.swift` decides when).
- **Status by push.** The server already tells the app over the control socket when the mode or a command changes.
  The status poll is only a safety net: every 1.5 s while the panel is open, every 30 s (with tolerance) while
  following, and none while the displays sleep or the session is switched away.
- **Asleep is off.** On `screensDidSleep` and `sessionDidResignActive` the Capy hides and the monitors stop.

## Liquid Glass

On macOS 26 the Capy and the panel use `NSGlassEffectView` (the same material as the menu-bar popover), with a
round glass disc for the Capy and an 18 pt glass card for the panel; buttons use the glass bezel. On macOS 14 and 15
they fall back to `NSVisualEffectView` (`.hudWindow`). With Reduce Transparency on, both use a solid window
background. The panel follows Settings › Theme (light, dark or the system's) and long answers scroll inside the
panel instead of being cut at 14 lines.

## Delivery

1. Parity: server entry points (`companion_command`, Active-mode `toggle_hub`) and the agent-step rules.
2. Energy: event-driven following, lookup at rest, slower safety-net polling, sleep handling.
3. Liquid Glass look, theme, scrolling answers, and the docs.
