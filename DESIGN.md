# Capy Space interface

Capy is a desktop workspace for asking questions, revisiting screen history, finding files, and using local tools. Show the action and its state where people need them. Keep the overlay ready for a quick question and the window suitable for longer work.

## Layout and navigation

- Keep Ask Capy, screen history, files, and clipboard within easy reach. On narrow windows, use a compact workspace bar and a full navigation drawer. Keep the command palette reachable in both layouts.
- Keep answer sources and model details in an optional inspector. Dock it when the user chooses and there is enough room for the reading column. Use the same inspector as a dialog on narrower displays and return focus to its trigger when dismissed.
- Settings › Appearance & shortcuts holds the shortcut editor on both platforms. On a Mac it saves `mac_*` keys to config.json and asks the app to register them again, then names any shortcut another app holds. Every shortcut except the one that opens Capy can be turned off with Delete.
- Settings › Toolbox lists every tool (`app/toolbox.py`, one file per tool in `app/toolbox_tools/`) with a switch and its shortcuts. Each change saves at once, and the page names any clash with another tool, a core Capy shortcut, the system, or another app. A tool stays hidden until its shortcut is pressed, and the shortcut opens it in under 100 ms: native tools attach a handler to `ToolboxHub` (Mac) or `toolkeys.py` (Windows) instead of waiting on the server.
- On macOS, group display and zoom controls under **View**, permission and key controls under **Shortcuts**, and diagnostics under **Troubleshooting**. Keep frequently used commands at the top level.
- Use the existing shell and workspace layouts in `app/web/navigation.css` and `app/web/workspace.css`. Check tab order, dismissal, and focus after changing any responsive layout.
- An empty Ask Capy is a centered greeting (the Capy icon, the page title in rounded type and one line on what to ask) over the composer, with shortcuts as chips beneath and the chat toolbar quietly at the top. In a conversation, the user's turns sit in an accent-tinted bubble and Capy's replies are plain text in the reading column.
- The sidebar groups its pages: Ask Capy, then the library (Screen history, Files, Clipboard), then a **Tools** group with the most-used tools (Snippets, Meeting notes, Quick file fixes, Keep awake) and **All tools**. On the collapsed rail a group's label becomes a hairline.
- In the full-screen overlay, Ask Capy's empty page puts a section for each of the most-used tools under the composer (`app/web/overlay-home.js`): **Tools**, a Control Center-style grid that matches the menu-bar hub (a round icon over a short name, filled with the accent while a tool is on and red while meeting notes are live); **Clipboard**, the latest copies, images included, where a click copies one again; and **Snippets**, the triggers to type. Tools that act on the screen (Click to Do, Screenshot, Scrolling shot, Windows, Drop shelf) ask the Mac app to run them with `run-tool:<id>`, which hides the overlay first. The sections leave once a conversation starts.
- Put the overlay composer near the top of Ask Capy, with a compact navigation rail and one page heading. Let the conversation grow in the same reading column. Keep draft attachments and window confirmation in the composer flow, and place answer actions next to the answer they affect.
- Use labeled rows for the command palette and tool directory. Give each action one entry in the palette and use its search keywords for alternate wording.

## Materials, color, and type

- Place translucent material on the sidebar, toolbar, and floating menus. Use quiet, solid surfaces for the composer, replies, and dense settings. Keep the live overlay legible over both a bright and a dark desktop, and use opaque surfaces with Reduce Transparency.
- Color, type, depth, motion tokens and the window chrome live in `app/web/theme.css`, which loads last. The direction is quiet, native and warm: neutral grays, one accent, hairlines instead of boxes, and soft shadows only on what floats (the composer, popovers, the palette). Layout stays in the earlier sheets.
- Use the accent only for focus, selection, and the primary action. On a Mac the host sends the system accent color; the page keeps accent text and labels on accent fills at 4.5:1 whatever accent the user picks. Accompany color-coded status with a label or an accessible name.
- In window mode on a Mac, the host draws a transparent title bar and the sidebar material behind the page. The page leaves the sidebar clear and reports its width, so the strip under the traffic lights can move the window.
- Use the platform system font (SF Pro, Segoe UI Variable) at native sizes. Keep the rounded face (`--rounded`) for Capy's own voice: the brand name and the Ask Capy greeting. Build hierarchy with size and weight, keep command and navigation labels legible in narrow windows, and keep long replies at a comfortable reading width. Use tabular numerals for status counts and measurements.
- Share the page-title, section-heading, control-height, and surface-radius tokens across workspaces. Keep task-specific layout where it helps, such as the Clipboard list and preview, the screen history grid, and the docked chat context panel.
- Match names in the sidebar, command palette, and native menus. Use **Files**, **Meeting notes**, **Image Creator**, and **Settings** for the corresponding destinations. Keep AppKit's standard controls and accessibility behavior on native surfaces.
- On a Mac, the menu-bar icon (`macos/Sources/CapySpace/MenuBarIcon.swift`) is a quiet live status: Capy with one small badge for background work. An accent dot means a reply finished after Ask Capy closed (a click opens it), an accent ring means a reply is still being written or Click to Do is reading the screen, red means meeting notes are being taken, and grey (orange without Screen Recording access) means screen history is paused. The tooltip and VoiceOver label name the state. Nothing animates, and the badge is redrawn only when the state changes.
- Allow page zoom through 200% in the macOS **View** menu. Make short or narrow layouts scroll or reflow so focused controls stay visible.

## Interaction and motion

- Show press feedback where the user acts. Keep pressed controls, entering dialogs, and newly sent messages responsive with short transform animations. Open, dismiss, and focus surfaces immediately.
- Animate entry once. Keep streamed replies and content reflow steady. Use a static state indicator and immediate feedback with Reduce Motion.
- Give the composer a visible drop target during a file drag. Keep the attachment button available for keyboard use.

## Review and verification

1. Review rendered screens in light and dark appearance, including the normal window, the overlay, a narrow window, and the command palette and dialogs they open. Include long content, loading, error, and empty states when those states change.
2. Use the same browser fixtures as CI to run axe against the main shell and floating controls. Check keyboard navigation, focus restoration, reflow at 320 CSS pixels, forced colors, reduced motion, and reduced transparency. The tests are in `tests/test_web_shell_ui.py`. Install `playwright@1.58.2` and `axe-core@4.10.3` in the test environment.
3. On a Mac, use the menu-bar item and switch between window and overlay. With VoiceOver, confirm the Capy status item, menus, current workspace, composer, and context controls have clear names. Verify the focus return after closing a dialog. Check narrow widths and for clipped controls at 200% zoom. Automated results cover the fixture, and the installed Mac app needs its own check.
4. Run [Hallmark](https://github.com/Nutlope/hallmark) in app scope for visual consistency checks. Use the browser fixtures to judge rendered routes and states. Review raw spacing findings against tested layout behavior before harmonizing spacing across existing controls.

Design references for future changes are [Impeccable](https://github.com/pbakaus/impeccable) for refinement, [Vercel Web Interface Guidelines](https://github.com/vercel-labs/web-interface-guidelines) for code review, [Accessibility Engineering](https://github.com/addyosmani/agent-skills/tree/main/skills/accessibility-engineering) for accessibility review, and [UI/UX Pro Max](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill) for typography and palette exploration. Use [Apple’s macOS Human Interface Guidelines](https://developer.apple.com/design/human-interface-guidelines/designing-for-macos) for native behavior and [WCAG 2.2](https://www.w3.org/TR/WCAG22/) for the web interface.
