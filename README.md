# 🎙 Notetaker for Mac

**One shortcut to record a meeting. One more to get clean notes.**

Press **⌃⌥R** (Control + Option + R) to start recording. Press it again and, a minute or two later, you get
structured meeting notes: summary, decisions, action items with owners, and every number and deadline mentioned.

Free to run. Your notes stay on your Mac. Works with English, Hindi and Marathi in the same meeting.

## ⬇️ Download

**[Download Notetaker.dmg](https://github.com/sahil23032001/notetaker/releases/latest/download/Notetaker.dmg)** (Apple Silicon Macs, M1 and newer)

1. Open **Notetaker.dmg** and drag **Notetaker** into **Applications**.
2. Open it. If macOS says it can't verify the app, go to System Settings → Privacy & Security and click **Open Anyway**.
3. Add your API keys and allow permissions ([setup steps](#then-either-way)).

On an Intel Mac, [build it yourself](#option-b-build-it-on-your-own-mac).

---

## Why I built this

I'm a Product Manager. In reviews with senior PMs, the useful feedback comes fast: "tighten this metric",
"talk to ops before you commit to that date", "who owns this?". I'd be half-listening and half-typing,
and I still lost things. The meeting-bot tools I tried either cost money, joined calls as a visible bot,
or couldn't handle a conversation that switches between English and Hindi in one sentence.

So I built a small Mac menu-bar app that does just one job: **capture everything, then hand me the
feedback as a checklist I can act on.**

## What you get after every meeting

```markdown
TITLE: PRD review – vendor onboarding flow

## Summary
3–5 sentence overview of what was discussed.

## Key points
- ...

## Decisions
- ...

## Action items
- [ ] Re-cut success metric to activation, not sign-ups — Owner: Sahil — Due: Friday
- [ ] Check with ops on go-live date — Owner: [unclear] — Due: not stated

## Numbers, dates & references mentioned
- ...

## Open questions
- ...
```

Plus the full transcript and the recording, all searchable in the Meetings window.

## How it works

```
 ⌃⌥R ──► record mic (.wav) ──► split into ~10 min parts, skip silent ones
                                          │
                                          ▼
                 Groq Whisper large-v3 or OpenAI (speech → text)
                                          │
                     clean-up: drop silence, repeats & known Whisper "hallucinations"
                                          │
                                          ▼
        Gemini / Groq / Claude / OpenAI (text → notes, tried in your chosen order)
                                          │
                                          ▼
                  Markdown file in ~/Documents/Meeting Notes + Meetings window
```

### The prompting, briefly

Most of the quality comes from a few simple rules rather than clever tricks:

- **A strict output template.** The model must reply in an exact format (title, summary, key points,
  decisions, action items, numbers, open questions), so every note looks the same and is easy to scan.
- **"Only use what is in the transcript."** The prompt forbids inventing names, figures, dates or decisions.
- **`[unclear]` instead of guessing.** If an owner or date isn't said, the note says so, which is
  better than a confident wrong answer.
- **Action items as checkboxes with Owner and Due.** Feedback turns straight into a to-do list.
- **Whisper gets a spelling list, never instructions.** Your jargon (product names, acronyms) goes in
  `CONTEXT` so it's spelled right. Full sentences are kept out, because Whisper repeats them back when the audio is quiet.
- **Silence is never sent.** Quiet chunks are skipped, because Whisper tends to invent text
  ("Thanks for watching!") when it hears nothing. Known phrases like that are filtered out too.

### Pick your AI providers

Notetaker isn't tied to one AI company. Add any keys you have, set the order in Settings, and it uses
the first one that works. If one fails or hits its free limit, it moves to the next by itself.

| Provider | Speech to text | Writes the notes | Cost |
|---|---|---|---|
| **Groq** | ✅ Whisper large-v3 (default) | ✅ open models (gpt-oss, Llama, Kimi, Qwen) | Free tier |
| **Google Gemini** | — | ✅ newest Flash (default) | Free tier |
| **OpenAI** | ✅ gpt-4o-transcribe / Whisper | ✅ GPT mini models | Paid, optional |
| **Anthropic (Claude)** | — | ✅ Claude Sonnet | Paid, optional |

Default order: transcription `groq → openai`, notes `gemini → groq → claude → openai`.
You can also add several keys for the same provider as backups.

### Tech stack

| Part | What's used |
|---|---|
| App & menu bar | Python, `rumps`, PyObjC (WebKit window) |
| Recording | `sounddevice`, `soundfile`, NumPy |
| Global shortcut | `pynput` (+ `notetaker://` URL scheme) |
| Speech to text | Groq `whisper-large-v3` (OpenAI transcription as optional fallback) |
| Notes | Gemini Flash (newest picked automatically), Groq-hosted open models, optional Claude / OpenAI |
| Reliability | Retries with backoff, backup keys, automatic switch to the next provider |
| Packaging | PyInstaller → `.dmg`, built automatically by GitHub Actions on macOS runners |

---

## Install (once, about 3 minutes)

### Option A: download the ready-made app (no Python needed)
1. [Download Notetaker.dmg](https://github.com/sahil23032001/notetaker/releases/latest/download/Notetaker.dmg) from the latest release.
2. Open it and drag **Notetaker** into **Applications**.

The ready-made app is for Apple Silicon Macs (M1 and newer). On an Intel Mac, use Option B.

### Option B: build it on your own Mac
1. Download this repo (**Code → Download ZIP**) and unzip it anywhere, or `git clone` it.
2. **Double-click `build_dmg.command`.** (If macOS blocks it: right-click → Open.)
   It needs Python 3 just for building; if it's missing, the window tells you where to get it.
3. When it finishes, open **Notetaker.dmg** and drag **Notetaker** into **Applications**.

### Then, either way
4. Open **Notetaker** from Applications. A 🎙 appears in the menu bar and the Settings window opens.
5. In **Settings → API keys**, paste your two free keys and press **Save settings**
   (keys are checked automatically; OpenAI and Claude keys are optional and can be added the same way):
   - **Groq** – console.groq.com → API Keys → Create API Key
   - **Gemini** – aistudio.google.com → Get API key → Create API key
6. Allow permissions when macOS asks. For the shortcut, also turn on **Notetaker** in
   System Settings → Privacy & Security → **Input Monitoring** and **Accessibility**, then quit and reopen Notetaker.
7. 🎙 → **Open at login** so it's always ready.

You can delete the build folder afterwards; the app in Applications is all you need.

## Using it

| Action | What happens |
|---|---|
| ⌃⌥R | Starts recording – "Tink" sound, menu bar shows 🔴 00:00 |
| ⌃⌥R again | Stops – "Pop" sound, ⏳ while working |
| A minute or two later | The Meetings window opens on your new notes |

**Meetings window** (🎙 → Show meetings): every meeting by day, search across notes and
transcripts, notes / transcript tabs, playback, and a Record button. **Settings** is at the bottom left.
It opens in Notetaker's own window (no browser needed), with a Dock icon while it's open.

**Tip:** add the words your team uses (product names, acronyms, people's names) under the spelling list
in Settings. Transcripts get noticeably better.

## Start recording from anywhere (links)
`notetaker://toggle`, `notetaker://start`, `notetaker://stop`, `notetaker://open`.
Use them in Apple's Shortcuts app (with its own keyboard shortcut), Siri, Raycast, Alfred or a Stream Deck.
Step-by-step guide: Settings → Start recording from anywhere.

## Backup keys
Settings → API keys → paste a second key → **Add as backup**. When a key reaches its free limit,
Notetaker switches to the next key, then to the next service, by itself.

## Deleting and auto-delete
Open a meeting → **Delete recording** (keeps notes) or **Delete meeting**. Settings → **Storage** can
remove old recordings or whole meetings automatically. Everything goes to the Trash, so it can be restored.

## Where things are
- Notes: `~/Documents/Meeting Notes` (Markdown files, plus recordings in `audio/`)
- Settings and keys: `~/Library/Application Support/Notetaker/config.env` (only your user can read it)
- Log: `~/Library/Logs/Notetaker.log` (Settings → Show log)

## Privacy
Recordings, notes and keys are stored only on your Mac. Audio is sent to Groq for transcription and the
transcript to your chosen notes provider. On Gemini's free tier Google may use what you send to improve
its products. For confidential meetings choose **Groq only** under "Who writes the notes" in Settings.

## Online meetings on headphones
The app records your microphone. On speakers it hears everyone; on headphones only you.
To capture both sides: install BlackHole 2ch (free, existential.audio/blackhole), create an
Aggregate Device (mic + BlackHole) and a Multi-Output Device (headphones + BlackHole) in
Audio MIDI Setup, use the Multi-Output as your sound output, and set `INPUT_DEVICE=Aggregate Device`
in the settings file.

## Sharing with colleagues
Send them **Notetaker.dmg**. Because it isn't signed with a paid Apple Developer ID, macOS will say
it can't verify the app the first time. They open System Settings → Privacy & Security, scroll down
and click **Open Anyway**. Each person adds their own keys in Settings.

The DMG is built for the type of Mac it was built on (Apple Silicon or Intel).

## Troubleshooting
- **Shortcut does nothing:** turn Notetaker on under Input Monitoring and Accessibility, then quit and reopen.
  After rebuilding the app, turn it off and on again there (macOS treats a rebuilt app as new).
- **No sound recorded:** System Settings → Privacy & Security → Microphone → Notetaker on.
- **"Notes could not be written":** the transcript is still saved. Settings → Check keys.
- Anything else: Settings → Show log, and send the last lines.

## For developers
- Run without building: `setup.command` once, then `start.command`. Settings from `config.env` in this folder are used.
- Build in CI: `.github/workflows/build-mac.yml` builds the DMG on GitHub's Macs whenever you
  run it by hand (Actions → *Build Mac app* → Run workflow; download *Notetaker-dmg* from the run) or push a `v*` tag,
  which also publishes the DMG as a GitHub Release.
- Change the notes format: edit `SUMMARY_PROMPT` in `notetaker.py`.

## Roadmap ideas
- Speaker labels ("who said what")
- Send action items straight to Jira / Notion / Linear
- Signed and notarised build so colleagues skip the security warning

Feedback and PRs welcome.
