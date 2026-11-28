# Notetaker for Mac

Press **⌃⌥R** (Control + Option + R) → it records. Press again → you get meeting notes.
Free to run: Groq turns speech into text, Gemini writes the notes.

## Make the app (once, about 3 minutes)

1. Unzip this folder anywhere.
2. **Double-click `build_dmg.command`.** (If macOS blocks it: right-click → Open.)
   It needs Python 3 just for building; if it's missing, the window tells you where to get it.
3. When it finishes, open **Notetaker.dmg** and drag **Notetaker** into **Applications**.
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
Everything runs only on your Mac.

Each note has: summary, key points, decisions, action items (owner/due date), numbers & dates
mentioned (EMD, deadlines, NIT numbers), open questions, and the full transcript.

## Start recording from anywhere (links)
`notetaker://toggle`, `notetaker://start`, `notetaker://stop`, `notetaker://open`.
Use them in Apple's Shortcuts app (with its own keyboard shortcut), Siri, Raycast, Alfred or a Stream Deck.
Step-by-step guide: Settings → Start recording from anywhere.

## Deleting and auto-delete
Open a meeting → **Delete recording** (keeps notes) or **Delete meeting**. Settings → **Storage** can
remove old recordings or whole meetings automatically. Everything goes to the Trash, so it can be restored.

## Backup keys
Settings → API keys → paste a second key → **Add as backup**. When a key reaches its free limit,
Notetaker switches to the next key, then to the next service, by itself.

## Where things are
- Notes: `~/Documents/Meeting Notes` (Markdown files, plus recordings in `audio/`)
- Settings and keys: `~/Library/Application Support/Notetaker/config.env` (only your user can read it)
- Log: `~/Library/Logs/Notetaker.log` (Settings → Show log)

## Sharing with colleagues
Send them **Notetaker.dmg**. Because it isn't signed with a paid Apple Developer ID, macOS will say
it can't verify the app the first time. They open System Settings → Privacy & Security, scroll down
and click **Open Anyway**. Each person adds their own keys in Settings.

The DMG is built for the type of Mac it was built on (Apple Silicon or Intel).

**For the dev team:** `.github/workflows/build-mac.yml` builds the DMG on GitHub's Macs.
Push this folder to a repo, then Actions → *Build Mac app* → Run workflow, and download
*Notetaker-dmg* from the run.

## Privacy
On Gemini's free tier Google may use what you send to improve its products. For confidential
meetings (bid evaluation etc.) choose **Groq only** under "Who writes the notes" in Settings.

## Online meetings on headphones
The app records your microphone. On speakers it hears everyone; on headphones only you.
To capture both sides: install BlackHole 2ch (free, existential.audio/blackhole), create an
Aggregate Device (mic + BlackHole) and a Multi-Output Device (headphones + BlackHole) in
Audio MIDI Setup, use the Multi-Output as your sound output, and set `INPUT_DEVICE=Aggregate Device`
in the settings file.

## Troubleshooting
- **Shortcut does nothing:** turn Notetaker on under Input Monitoring and Accessibility, then quit and reopen.
  After rebuilding the app, turn it off and on again there (macOS treats a rebuilt app as new).
- **No sound recorded:** System Settings → Privacy & Security → Microphone → Notetaker on.
- **"Notes could not be written":** the transcript is still saved. Settings → Check keys.
- Anything else: Settings → Show log, and send the last lines.

## Running without building (developers)
`setup.command` once, then `start.command`. Settings from `config.env` in this folder are used.
