# Capy Find and Shield

Press the Copilot key to ask Capy. Open **Tools** to find Capy Find. Manage protection in **Settings → Capy Shield**.

## Capy Find

Open **Indexed folders**, browse to one or more local folders, and press **Apply**. Select **Keep index updated** before applying if you want Find to follow filesystem changes. Applying an empty folder list clears the filename index. Use **Refresh index** for a manual rescan.

Filename and full-path searches work as you type. For example, `ext:pdf invoice !draft` finds PDF filenames containing “invoice” and excludes drafts. `folder: "project notes"` finds folders by name. Narrow by size or date with `size:>1mb` or `dm:today`. Use **Reveal** to select a result in Explorer. You can also type `Capy Find ext:pdf invoice` into the overlay’s home bar.

**Local semantic** searches by meaning when you press Enter. Results depend on overlap between the folders applied in Find and the documents covered by Capy’s content index. Ordinary filename searches need neither a model nor a content index. The scope and filters are documented in **Search help and index coverage**. [Everything search syntax](https://www.voidtools.com/support/everything/search_syntax/)

## Capy Shield

Open **Settings → Capy Shield**, or click the small lock in the header. Set **Protect outgoing data**, then press **Apply**. The lock shows the last status verified by Capy. If verification fails, it shows **Shield unverified**.

With protection on, a question you wrote can go to a listed cloud model only after Capy has swapped its personal details for labels, the on-device model has checked it, and you have confirmed the exact request. Images stay local. The inspector’s **Public request library** can send fixed public prompts to supported providers after you review the destination and exact request and approve it. Capy can use the public response with your private information locally. General web lookups, live translation and meeting transcription pause under protection. The setting governs Capy’s own features. Other apps have their own network access.

### Review a custom question or image

In Shield settings, open **Ask a cloud AI safely**, the request inspector. A Home message beginning with `Capy Shield:` can also open the inspector with your draft. You don't have to turn Shield off to ask a cloud model something.

Capy swaps names, email and postal addresses, phone numbers, card and account numbers, ID numbers, passwords, keys and private links for labels such as `[NAME_1]`. The same detail always gets the same label, **What the labels stand for** lists them, and Capy puts the real words back when it shows the reply. That list never leaves your computer. Names come from the people in your meetings, the on-device model and your own **Always hide** list: open it in the inspector and enter your name, employer, projects or anything else, one per line. The list is encrypted on this computer.

With Shield on, a question is held back if the on-device model couldn't finish checking it. Images and requests to LM Studio or another local server stay local previews. A scan can still miss a detail, so read the preview before you confirm.

1. Enter your question under **Private original** and choose **Prepare redacted copy**. The default scan combines local rules with Gemma to find private details. **Quick rules only** skips model inference. Review and edit **Text for the provider** to keep the facts the provider needs. **Copy to paste elsewhere** copies it for a chat app Capy isn't connected to. For an image-only question, you can leave this blank.
2. For an image, choose a local picture or attach it to your Shield message from Home. In the editor, cover anything you want hidden by dragging over it. Then select **Include the masked image**.
3. Select a provider and model, then **Preview exact request**. Check the destination, the outgoing text and the picture shown in the final review. This picture is rebuilt from the covered pixels, stripped of metadata and sized for transmission. Shield rechecks the text and image locally, masks detected faces and identifying OCR text, and reports unavailable scans. Names, handwriting, small faces, badges and backgrounds still warrant visual inspection. **Exact request JSON** shows the body that will be sent.
4. Choose **Confirm and send once** to send the reviewed request and get an answer. An edit requires a fresh preview. An approval expires after 90 seconds and is bound to the unlock session that created it. The provider receives the reviewed text and pixels, along with ordinary connection and account information. Shield keeps your private draft, original attachment, filename and chat history out of the provider payload.

The inspector’s **Public request library** offers 14 general questions for cases where you want external advice without including personal material. You can apply a provider’s general answer to your private text on-device using Gemma.

The provider picker names the credential environment variable. With protection off, for LM Studio or a local OpenAI-compatible server, map `capyshield-public` to a text model or `capyshield-vision` to a vision model. Either server could forward a request, so both use the same explicit review and confirmation flow.

For an independent local text client, open **Connect a local chat client**, create a key, and use base URL `http://127.0.0.1:18200/shield/v1` with model `capy-private`. The key works until revoked or Capy restarts. This endpoint accepts plain-text chat for Capy’s verified local engine. It operates while Capy is unlocked. A client that also uses its own cloud services, tools, telemetry or fallbacks controls those connections separately.

## Snippets

Open **Tools → Snippets**. Type a trigger such as `;sig` in any app and Capy replaces it with the snippet's text. To
make one, choose **New** and write the text. Capy suggests a trigger from it (`;home` for "Home address") and tells you
when a trigger is taken or would go off while you type another. **Clipboard → Make a snippet** starts from something
you copied. Opening another snippet or page saves your edit, and **Undo** brings back one you deleted. A snippet can include `{date}` (or `{date:YYYY-MM-DD}`, `{date+3d}`), `{time}`, `{clipboard}`, `{cursor}` for where the
caret ends up, and fill-ins: `{field:Name}` or `{choice:When=today|tomorrow}` ask before the text goes in. An **AI**
snippet rewrites the text you copied with the local model: copy some text, then type `;fix` (spelling and grammar) or
`;short` (make it shorter).

Snippets never run in password fields or while secure keyboard entry is on. Typed characters stay in a short buffer in
memory and are never stored or sent; only a matched trigger reaches Capy. On a Mac, snippets need **Input Monitoring**
and **Accessibility** for Capy Space. On Windows a small helper (`snippets_win.py`) watches the keyboard and types the
text; new lines go in as Shift+Enter so chat apps don't send a half-written message.

## Fix selected text (Mac)

Select text in any app and press **⌃⌥F**. Choose **Fix spelling and grammar**, **Make it shorter**, a tone, a language or
**Reply yes**, **Reply no**, **Reply that you’ll get back to them**, summarize or explain it, make a table that
pastes into a spreadsheet, or type what you want ("turn this into bullet points"). Capy shows the new text first: **Return** puts
it in place of your selection, **⌘C** copies it and **Esc** leaves everything as it was. For a
reply, a summary or an explanation, Return copies it.

It works on clips too: in the clipboard list (**⌃⌥V**), choose a clip and press **⌥F**, or right-click it. **⌥N** keeps the
clip as a snippet and tells you what to type.

When you copy the same text on three separate occasions, the clipboard list asks if you want it as a snippet. **Not Now**
ends that for good for that text. Capy keeps only a count for this, and never asks about passwords, codes or single words.

The local model does the work, so the text stays on your Mac, and Capy doesn't save it. It takes up to 8,000 characters
at a time and never reads password fields. It needs **Accessibility** for Capy Space. In apps that don't share their
selection, Capy copies it, reads it and puts your clipboard back. If the selection changes while Capy works, the new
text is copied instead of pasted. Change the shortcut or turn the tool off in **Settings → Toolbox**.

## Quick file fixes

Open **Tools → Quick file fixes**, or type “shrink”, “convert” or “rename” in the launcher. You can also select files in Finder or Explorer and right-click. On a Mac, choose **Quick Actions** or **Services**, then **Quick fix with Capy**, **Shrink with Capy** or **Add to Capy drop shelf**. On Windows, choose **Capy Space → Quick fix** or **Shrink**. Windows 11 shows these under **Show more options**.

- **Shrink** saves a smaller copy beside each picture, PDF or video. Choose **Light**, **Balanced** or **Smallest**. If a file is already as small as Capy can make it, no copy is saved.
- **Resize** sets the longest side of a picture in pixels, or scales it by a percentage.
- **Convert** turns pictures into JPG, PNG, WebP, PDF or HEIC. HEIC needs a Mac. It turns videos into MP4, MOV, GIF or M4A audio.
- **Make a PDF** puts pictures into one PDF, one page each. **Combine PDFs** joins PDFs in the order shown.
- **Rename** previews new names from a pattern. The pattern can use `{name}`, `{n}`, `{n:02}`, `{date}` and `{parent}`, along with find and replace and a naming style. **Suggest names with AI** asks Capy's local model for descriptive names based on each file's name, dates and a short text snippet. You can edit any name before you rename. **Undo last rename** puts the old names back.

Originals are never changed or overwritten. Everything runs on this computer. Videos need ffmpeg (`winget install Gyan.FFmpeg` or `brew install ffmpeg`). Without ffmpeg, a Mac can still shrink and convert videos to MP4 or MOV with its built-in `avconvert`. AI names need Capy to be unlocked. Patterns work while it's locked.

## Drop shelf

Start dragging files, then shake the pointer quickly from side to side. A small shelf appears under the pointer. Drop the files on it, go to wherever they need to be, then drag them out again. Drag the pile at the top to take them all, or drag single files from the list. On Windows you can select several files in the list first. Files you drag out leave the shelf. **Quick fix** opens the files in Quick file fixes. **Share** (Mac) or **Copy** (Windows) passes them on. **✕** clears the shelf.

Turn the shelf off, or give it a shortcut, in **Settings → Toolbox**. While the mouse button is up, watching for the shake costs almost nothing. The pointer is only sampled while you hold the button.

## Capy Screenshot

Press **⇧⌘S** on a Mac or **Ctrl+Alt+S** on Windows. The screen under the pointer freezes:

- On a Mac, **click** a window or **drag** over an area, with nothing to switch between. **Return** takes the whole
  screen and **R** takes the last area again. While dragging, **Shift** makes a square, holding **Space** moves the area
  and the arrow keys adjust its edge. Hold **⌥** as you finish to open the shot in the editor straight away.
- On Windows, drag over an area, press **Space** and click a window, or press **Return** for the whole screen.
- The loupe beside the pointer shows the pixels, the position and the color under it. **C** copies that color as hex,
  and the arrow keys move the pointer by one point for exact edges (on a Mac, ten with Shift, and **L** hides the
  loupe). The selection shows its size as you drag.
- **Esc** or a right-click cancels.

Each shot is copied to the clipboard, saved as a PNG in **Pictures › Capy Screenshots**, and listed in Clipboard
history. A few seconds later the file gets a name from what's in it, such as "Delta receipt 2026-12-31 at 14.03.22.png".
Turn that off with **Name screenshots by what’s in them** in Settings. A preview in the corner offers **Edit**, **Copy text**, **Pin**, **Ask Capy**, **Calendar** and **Copy table**, and goes away after a few seconds. On a
Mac it also has **Copy image**, which works with Capy Shield on too, and you can drag its picture into any app, such as
an email or a chat.

**Edit** opens the shot in the editor. Pick a tool, or press its letter: **A**rrow, Box (**R**), **H**ighlight,
**B**lur, **T**ext, Step (**N**, numbered 1, 2, 3…), **M**easure and Color (**I**). Drag with Measure to see a
distance, or click to measure the space between the edges around a point. **Copy** (⌘C / Ctrl+C) copies and saves the
marked-up shot, **Save as…** picks a file, and **Undo** (⌘Z / Ctrl+Z) removes the last mark.

On a Mac, a mark stays selected after you draw it: drag it to move it, drag its handles to reshape it, pick a color or
size to change it, or press **Delete**. **S** selects any other mark, and clicking text with the Text tool lets you
retype it. **1** to **8** pick a color, **[** and **]** the size, and **Shift** keeps a line straight or a box square. ⇧⌘Z
redoes. Pinch, ⌘-scroll or press ⌘+ to zoom in, scroll to look around and press ⌘0 to fit. **Return** copies the shot,
closes the editor and goes back to the app you were in, ready to paste. The less common tools are under **More**, and
Capy starts with the tool, color and size you used last.

**Pin** keeps a shot above every app, handy for copying numbers from one window to another. Drag it to move it, scroll
or pinch to zoom, hold ⌘ (Ctrl on Windows) while scrolling to fade it, and double-click or press Esc to close it.
Right-click for Copy, Edit, Copy text and Actual size.

In the Mac editor, **F** draws freehand, **O** spotlights a rectangle, and **C** crops a dragged area or finds the edges of a flat region on click. **E** fills a dragged region using the surrounding pixels. It works best on simple backgrounds. Under **Image**, add a gradient frame, resize, place a second image beside or below the first, overlay it at half opacity, or save both as a two-frame GIF. Mask detected text covers individual words. Inspect the result before sharing, as recognition can miss words. The original PNG and earlier copies are separate.

**Image → Upload PNG to S3** uses a presigned HTTPS PUT link for a single upload, only after destination review with Shield off. No permanent AWS keys are needed. Copy text also reads QR codes without opening their links.

**Copy text** reads the shot on this device (Vision on a Mac, Windows OCR) and copies the text.

On a Mac, **Ask Capy** opens the shot with Click to Do's actions: ask about it, summarize or translate it, or search for
it. **Calendar** reads the event in it and asks before adding it. **Copy table** copies the table in it, ready to paste
into a spreadsheet.

On a Mac the other keys are Shottr's too: **⇧⌘1** captures the whole screen at once, **⌃⌥⌘O** copies the text (and
QR codes) in an area without saving a shot, and **⌃`** reopens the last shot in the editor. Change any of them in
**Settings → Toolbox**.

**Scrolling capture** (off on a Mac unless you choose keys, Ctrl+Alt+R on Windows): drag over the part of the window that scrolls, then scroll down slowly, or
press **Auto-scroll**. Press **Done** when you reach the end. Capy joins the frames and keeps a sticky header or
footer only once. On a Mac, Auto-scroll needs the Accessibility permission.

Capy's own windows never appear in a shot or in screen sharing. With Capy Shield on, shots are saved but not copied
to the clipboard. Turn screenshots, saving and the Clipboard history entry on or off in **Settings › Features &
power**, and change the shortcuts in **Settings › Appearance & shortcuts**.

## Move your Toolbox setup to another Mac or PC

Open **Settings → Toolbox → Move your setup to another Mac or PC** and choose **Export setup**. You get one file
(`capy-toolbox-<date>.json`) with your tool switches and shortcuts, your snippets and, from a PC, your saved window layouts. On the
other computer, choose **Import setup…** and pick the file. Capy shows what would change before anything does, and you
can leave out shortcuts, snippets or layouts.

- **Shortcuts** move to the other keyboard the way Capy's own defaults pair up: ⌃ stays Ctrl, ⌥ becomes Alt and ⌘
  becomes Win, so ⌃⌥V on a Mac is Ctrl+Alt+V on a PC. A shortcut you already set on that kind of computer wins over a
  translated one. A shortcut the system, Capy or another tool already uses is skipped and named, never forced.
- **Snippets** are matched by trigger. One from the file replaces the snippet with the same trigger.
- **Window layouts** import on a PC only. They keep each window's place as a share of the screen, so they fit any display. Apps are matched
  across systems (Chrome, Edge, Firefox, Slack, Teams, Zoom, VS Code, Office and others; Finder pairs with File
  Explorer). Windows of apps Capy can't match are left out. A layout from another computer doesn't restore by itself
  when displays change: pick it from the saved list, and windows on a display this computer doesn't have go to the
  main one.

The file holds only settings, no screen history or clipboard contents. It isn't encrypted, so anyone with the file can
read your snippets.

### Advanced snippets

Type `;;` in any app on Mac, with Snippets on and Capy unlocked, to search your snippets by name, trigger or text. Use ↑↓ to choose, Return to insert and Esc to close. The ones you use most come first. An existing `;;` shortcut takes priority. Include enabled text templates with `{include:;sig}`, use `{choice:Plan=Basic|Plus}{if:Plan=Plus} with support{end}`, and count weekdays with `{date+3b}` (holidays count). Mac formatted paste supports bold, HTTPS links and a small PNG logo. Other platforms get plain text.

Form actions on Mac support `{tab}`, `{return}` and `{delay:250}` in milliseconds. Review the actions before insertion. Return may submit a form. Script actions prompt you to select a trusted local file for that insertion using JavaScript for Automation, AppleScript or zsh. The chosen program runs with your account access. No script or path is read from the template. Standard output is inserted as text. Keep actions in plain templates. Usage counts measure prepared expansions, including canceled insertions. The latest 40 replaced or deleted versions are retained in the local snippet file.

### Bring over a library

Open **Tools → Snippets → Import, sync and older versions**. Preview and confirm are separate. A TextExpander CSV needs abbreviation and snippet columns, with an optional label. Use UTF-8 and batches of up to 200 KB. The clipboard and cursor macros are translated. Review other macros and rich formatting as text before enabling imported entries.

On a Mac, quit Maccy and supply the full path to a closed copy of Storage.sqlite. Use a database with up to 1,000 items. Capy reads common UTF-8 text and pins, skips duplicates and recognized sensitive items, and can import PNG and TIFF images when image history is on. It assigns Capy pin keys, omits file references and keeps text without its original styling. Images require manual review. Capy cancels imports that would evict existing clipboard entries.

To sync selected templates, choose an existing local folder already synchronized across your devices. Use the same library passphrase on each device. Assign writers and readers in your folder provider. Choose Publish selected on a writer, Receive only for readers, or Sync both ways for your own devices. New and updated copies arrive disabled for review. Only selected templates and their images go into the encrypted file. The clipboard, statistics and revision history stay local. The app saves connection settings under device protection. Shield and locking suspend sync. Automatic checks are optional and run every five minutes. Keep a backup of your folder. Avoid simultaneous edits, especially offline. Divergent changes are left in place. Resolve by aligning the two versions or saving the local one with another trigger. Deleting a snippet locally does not recall shared copies. Disconnect removes local connection settings.
