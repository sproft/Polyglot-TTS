# Polyglot TTS

Polyglot TTS sits between Home Assistant and the Piper app. It splits each
reply into language runs, has Piper speak every run with a native voice, and
returns one audio stream. A Piper voice only speaks one language, so without
this an English voice reads Japanese as "Japanese letter" and Spanish with
English pronunciation.

## How languages are detected

- **Japanese** is found by its characters (kana, kanji and Japanese
  punctuation). Digits directly before or between Japanese characters are read
  in Japanese, so 3時 becomes "san-ji".
- **Spanish** shares the Latin alphabet with English, so the conversation agent
  must wrap every Spanish word or phrase in guillemets: «Me gusta el café».
  The marks are removed before speaking. If a reply has no marks at all,
  sentences containing ¿ ¡ ñ or accented vowels are read as Spanish.

## Options

| Option | Meaning |
|---|---|
| `piper_host`, `piper_port` | Where the Piper app listens (`core-piper`, `10200`). |
| `gap_ms` | Pause inserted where the language changes, in milliseconds. |
| `debug_logging` | Log at DEBUG level. Each spoken sentence is logged at INFO with its language runs. |
| `voices` | The voices Home Assistant can pick. Each has a `name`, an `english_voice`, and optionally a `japanese_voice` and/or `spanish_voice` (Piper voice names, as listed in the Piper app), plus optional `*_speaker` numbers for multi-speaker voices. |

The Japanese voice needs "Japanese support" turned on in the Piper app.

## Home Assistant setup

1. Start the app, then add the Wyoming Protocol integration with the app's
   hostname (shown on its Info page, for example `1a2b3c4d-polyglot-tts`) and
   port `10210`. This creates `tts.polyglot`.
2. In an Assist pipeline, choose `tts.polyglot` as text-to-speech, language
   `en_US`, and one of the configured voices (for example `aki`).
3. For Spanish, tell the agent in its instructions to wrap all Spanish in « ».

Streaming is supported, so replies start playing after the first sentence.
