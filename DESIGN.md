# Capy Space interface

Capy is a desktop workspace for asking questions, revisiting screen history, finding files, and using local tools. Show the action and its state where people need them. Keep the overlay ready for a quick question and the window suitable for longer work.

## Layout and navigation

- Keep Ask Capy, screen history, files, and clipboard within easy reach. On narrow windows, use a compact workspace bar and a full navigation drawer. Keep the command palette reachable in both layouts.
- Keep context and sources beside the conversation when space allows. On narrow windows, open the same controls in a dialog and return focus to the control that opened it.
- On macOS, group display and zoom controls under **View**, permission and key controls under **Shortcuts**, and diagnostics under **Troubleshooting**. Keep frequently used commands at the top level.
- Use the existing shell and workspace layouts in `app/web/navigation.css` and `app/web/workspace.css`. Check tab order, dismissal, and focus after changing any responsive layout.
- Put the composer near the top of Ask Capy. Keep its useful shortcuts in one row and use the Capy mark to identify the app and its replies.
- Use labeled rows for the command palette and tool directory. Give each action one entry in the palette and use its search keywords for alternate wording.

## Materials, color, and type

- Place translucent material on the sidebar, toolbar, composer, and floating menus. Use solid surfaces for reading and dense settings. Keep the live overlay legible over both a bright and a dark desktop, and use opaque surfaces with Reduce Transparency.
- Use the semantic palette in `app/web/navigation.css` and material tokens in `app/web/liquid.css`. Use the accent for focus, selection, and the primary action. Accompany color-coded status with a label or an accessible name.
- Use the platform system font. Build hierarchy with size and weight, keep command and navigation labels legible in narrow windows, and keep long replies at a comfortable reading width. Use tabular numerals for status counts and measurements.
- Share the page-title, section-heading, control-height, and surface-radius tokens across workspaces. Keep task-specific layout where it helps, such as the Clipboard list and preview, the screen history grid, and the docked chat context panel.
- Match names in the sidebar, command palette, and native menus. Use **Files**, **Meeting notes**, **Image Creator**, and **Settings** for the corresponding destinations. Keep AppKit's standard controls and accessibility behavior on native surfaces.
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
