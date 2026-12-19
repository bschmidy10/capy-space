# Capy Space roadmap (archived)

> Archived December 2026. This is the November 2026 plan from when the app was called MyRecall; every phase shipped
> except the native Command Palette extension, which was dropped.

Chosen on 2026-11-26. Order is the recommended build order (dependencies first, downloads last, riskiest last).

## Phase 1 – Polish and privacy (no downloads)
- [x] Merge "Find files" and "Ask my files" into one Files page (type a name to find, ask a question to get an answer)
- [x] Quieter by default: meeting prompt only for real call apps (not browsers) unless enabled, plus a Do-not-disturb switch
- [x] Light theme that follows Windows light/dark
- [x] Private browsing auto-skip (InPrivate/Incognito) and website exclusions by address
- [x] Auto-redact secrets in snapshots before saving (passwords, card numbers, IBANs, ID numbers)
- [x] Windows Hello lock before showing history, meeting notes or file answers

## Phase 2 – Safety net
- [x] Encrypted backup and restore (history, meeting notes, settings)
- [x] Weekly self-check (models, NPU, hotkeys) and a check for newer local models (asks before any download)
- [x] Guided real-world test: a Teams/Zoom call, Copilot-key voice, plugging in the charger

## Phase 3 – Capy everywhere
- [x] Floating mini ask bar over any app (Ctrl+Alt+A)
- [x] Explorer right-click: Summarize / Ask about this / Find similar
- [~] Windows search integration: myrecall: links (Win+R, Command Palette bookmark) done; a native Command Palette extension needs the .NET SDK (~250 MB, ask first)

## Phase 4 – Memory superpowers
- [x] AI clipboard: every copy remembered and searchable by meaning, with one-click actions
- [x] "Ask my life": one cited answer from screen history, files, meetings and clipboard together
- [x] Rewind time-travel view: scrub history like a video, with markers for meetings, files and moments
- [x] Onboarding tour plus a "what's new" page

## Phase 5 – Voice and brains (downloads, each confirmed first)
- [x] Natural on-device voice (e.g. Kokoro TTS, about 300 MB)
- [x] Real-time two-way voice conversation: streaming speech in and out, interruptible, with agent mode for live conversations
- [x] "Hey Recall" wake word (small always-on keyword model)
- [x] Deep think mode: a Inkling 2 Mini (Thinking Machines, Nov 2026, 17.6 GB + vision + DSpark drafter) for hard questions, with automatic routing from Gemma on the NPU

## Phase 6 – Agent
- [x] Do-it-for-me agent: operates apps via Windows UI Automation, with every step shown and approved; also usable from the voice conversation

## Notes
- 2026-11-26: Inkling 2 Mini on the Adreno GPU (llama.cpp b12804 OpenCL, bin\llama-opencl) benchmarked: prompt 28.0 vs CPU 29.3 tok/s, generation 5.5 vs 5.2 tok/s on battery - no gain for this model's quant, so deep think stays on the CPU.

