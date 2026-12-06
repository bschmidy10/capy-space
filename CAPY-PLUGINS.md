# Author a built-in public plugin

Add a `Plugin` entry to `PLUGINS` in `app/capyplugins.py`. Give it a stable ID, a display label, a description, and a tuple of `Request(id, label, prompt)` entries. Each prompt is the complete public user message. Offer bounded choices by writing one complete prompt for each format, audience, or depth. The decision-review plugin demonstrates brief and workshop formats.

Keep every prompt useful on its own with fictional examples or public instructions. Review the literal text that will leave the device. The manifest accepts only these display strings, IDs, and fixed prompts. Provider credentials, endpoints, and model selection belong to Shield’s reviewed adapters.

The UI reads the catalog from `plugins/status`, previews a selection with `{plugin, request, provider, model?}`, and shows the exact endpoint, model, and JSON body. Confirmation and discard each take only `{token}` on the Plugins route. The token expires after 90 seconds and binds one request to its installation, Windows Hello grant, and policy revision.

For private application, pass the user’s private task as `text` and the public answer as `reference` to `shield/local`. The on-device model receives the reference as quoted material. Display its response as plain text.

Add a fixture that verifies the literal public prompt and final wire body for a representative choice. Run the provider tests with an in-memory transport.

## Private quote comparison

`plugins/status.local_plugins` lists first-party tools that operate locally. The quote tool also has an optional public worksheet under plugin `quote-compare`, request `checklist`. Preview and confirm that worksheet through the usual public routes. Its prompt is independent of both files.

POST both files in one authenticated JSON request to `/api/utilities/plugins/quote-compare`. The required fields `a` and `b` each contain exactly `format` (`pdf` or `text`) and `data` (standard base64). Keep filenames in the browser. Optional fields are `ocr` (boolean, default false) and `checklist` (up to 2,000 characters of local reference text). Uploads and extracted text live in memory for this request.

The body limit is 3 MiB. Each file may contain up to 1 MiB, 12 PDF pages, 8,000 extracted characters, and 200 nonblank lines. Text files use UTF-8. The trusted local model reviews each source separately with a 16 KiB UTF-8 prompt limit. Larger sources require a shorter selection. PDF OCR supports a single JPEG painted across a scan page, up to 4 megapixels and 4,096 pixels per side. Check the original for unsupported pages, embedded graphics, and annotations.

The result contains `rows` and `warnings`. Each row has a topic `id`, a `label`, and an `a` and `b` result with `status` and `citations`. A citation carries the full extracted `excerpt`, `method` (`text` or `ocr`), and one-based `line`. A PDF citation also carries its one-based `page`. Text files use a null page. The backend verifies the local model’s line selection and literal phrase against that source. A missing term means the model identified no evidence in the reviewed text. OCR evidence, inconsistent references, and ambiguous terms require review.

## Sports Scores

Chat fetches a new ESPN scoreboard for each recognized sports-score question, including when Capy Shield is enabled. Only the league and date go to ESPN. The scoreboard view uses optional league subscriptions to display periodically updated scores. Ask Capy to open Sports Scores to manage those subscriptions.

The installed `sports-scores` tool is listed in `local_plugins`. Use authenticated POST actions `plugins/sports-status` and `plugins/sports-games` with an empty JSON object for the local subscription status and cached snapshot. `plugins/sports-settings` accepts exactly `{leagues:[...]}` with up to five distinct supported league IDs. An empty array opts out. These actions return the corresponding scorefeed results. The app scheduler owns feed updates.
