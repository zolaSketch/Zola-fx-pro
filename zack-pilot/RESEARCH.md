# RESEARCH.md — OpenAI Skydive: what is public, what is our design

Written before any Zack Pilot code. Sources read in full:

- OpenAI launch post: https://openai.com/index/meet-skydive/
- Feature page: https://learn.chatgpt.com/docs/features/skydive
- Help article: https://help.openai.com/articles/20001745
- System-card appendix: https://deploymentsafety.openai.com/gpt-6-1-terra/skydive
- API computer-use guide: https://developers.openai.com/api/docs/guides/tools-computer-use
- Reviews/demos: VentureBeat, MacStories, christos.studio (Dec 2026, urls in
  the repo commit history / final report). Internal implementation is closed;
  everything below separates **CONFIRMED** (stated by OpenAI or consistently
  reported) from **OUR DESIGN** (Zack Pilot's own choice).

## How it sees the screen — CONFIRMED

- Sends a **live video feed of the whole desktop** continuously instead of the
  old request → screenshot → one action → screenshot loop. The model can see
  the screen *while actions run*, and gains a sense of time passing.
- Voice goes to the model **directly as streaming audio tokens** (not
  speech-to-text first). Text and voice can be mixed in one session.
- Inference stack was rebuilt to stream real-time audio+images to the model;
  the model behind it at launch is GPT‑6.1 Terra.

OUR DESIGN (Zack Pilot): providers differ. Where a provider offers a native
live channel (Google Gemini Live over WebSocket), Zack Pilot streams frames
and audio into that channel continuously (`GoogleLiveSession`). Where it does
not (Anthropic/OpenAI/OpenRouter/Ollama…), Zack Pilot keeps a **persistent
rolling session**: a capture thread runs at 15–30 fps, a change detector drops
unchanged frames, unchanged regions are not re-sent, and each new model
response is *streamed* so every action executes the moment it arrives — never
waiting for a full screenshot round trip or the end of the reply. The capture
thread never stops while the model thinks.

## How voice works / acting early — CONFIRMED

- Speak or type; switch mid-session. It **often starts the first step while
  the user is still describing the task** (demos: opens Chrome while the
  sentence is still being spoken). It can tell speech addressed to it from
  background conversation (reported).
- Overlay: on-screen text, drawings, annotations, circling where to click;
  customizable colors; mouse-speed setting.
- Skydive can be the primary cursor; pinch-to-zoom unsupported at launch.

OUR DESIGN: partial transcripts (browser Web Speech API, Whisper, or Windows
speech) feed a speculative planner. Only *reversible prep steps* (open app,
focus window, scroll) may start from a partial transcript, and they are
cancelled if the final transcript corrects them. Irreversible actions are
never speculative.

## Stop / interrupt / review — CONFIRMED

- On-screen **Stop** button; pressing **Escape twice within 1 second** stops;
  same shortcut toggles the session.
- **Moving the mouse (or typing) takes control back** — user input always
  wins over agent input; it may resume when the user pauses.
- Pauses and asks for review a few seconds before actions like **sending a
  message or permanently deleting files**; risky/mass actions are slowed or
  rejected. Real-time safety layer screens what the model is about to say/do;
  flagged items get a closer check and can be blocked before executing.
- Privacy: screen/audiomicrophone imagery is **not saved or retained**; a
  transcript, a text screen summary, and an action record *may* be kept only
  if a safety check flags something.

OUR DESIGN mirrors this locally: Esc‑Esc watcher, mouse-move override, global
Stop (UI + hotkey), mandatory confirmation for send/pay/delete/install/etc.,
per-app allow/deny lists, on-screen text treated as untrusted data (never
instructions), nothing recorded to disk by default, local audit log contains
action types only — never screen content or keys.

## Speed tiers — CONFIRMED (vendor figures, not independent)

- Response time **17× faster on Default, 26× on Fastest** vs the older
  ChatGPT computer use (GPT‑6.1 Terra, Fast tier). "Over 10× faster" overall.
- OSWorld 2.1: similar accuracy, ~2 min/task vs ~11 min before (>5×);
  reported median human time 1.6 h/task.
- Usage budgets (Pro 100/200/500, Business Premium) and the Fastest tier's
  much higher draw are published in the launch post. Background listening
  counts toward usage even when silent.

OUR DESIGN / honesty rule: 17× is OpenAI's number for *their* model+stack.
Zack Pilot must **measure** its own ratio with the built-in benchmark
(screenshot-loop vs live mode, same task, same provider) and print the real
number. It is a target, not a claim. Speed ideas beyond the loop: planner +
fast actor split, batched actions in one streamed reply, UIA element ids
instead of guessed pixels, change-only frames, layout cache, speculative
start, local actor models (e.g. Ollama) with zero network round trip.

## Limits — CONFIRMED

- Launch Dec 14, 2026: ChatGPT desktop app, macOS 26+ (Pro outside
  EEA/UK/Switzerland; Business Premium globally). Update Dec 18: Windows
  (Win10 2004+/Win11) rolled out. Screen Recording + Accessibility (macOS)
  permissions; on Windows, screen-recording prompt + microphone.
- Still waits for apps/pages to load; some apps rate-limit input.
- No public API; closed implementation.

## Zack Pilot mapping (each feature → research basis)

| Skydive behaviour (confirmed) | Zack Pilot |
|---|---|
| Live video feed, sees screen while acting | LiveSession rolling feed; Gemini Live native WS when available |
| Audio tokens stream; start while user talks | Partial transcripts → speculative reversible steps |
| Esc twice / Stop / mouse takeover | StopController + mouse-move override + UI Stop |
| Pause before send/delete | SafetyGate mandatory confirmation |
| Nothing saved | No frame/audio disk writes; action-type audit only |
| 17×/26× speed | Built-in benchmark prints *measured* ratio (see BENCHMARK notes in README) |

Anything not listed above as confirmed is Zack Pilot's own design, built to
match or beat the public behaviour with bring-your-own-key providers.
