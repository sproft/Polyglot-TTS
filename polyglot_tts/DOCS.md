# Polyglot TTS

Polyglot TTS sits between Home Assistant and the Piper app. It splits each
reply into language runs, has Piper speak every run with a native voice, and
returns one audio stream. A Piper voice only speaks one language, so without
this an English voice reads Japanese as "Japanese letter" and Spanish or
German with English pronunciation.

## How languages are detected

- **Japanese** is found by its characters (kana, kanji and Japanese
  punctuation). Digits directly before or between Japanese characters are read
  in Japanese, so 3時 becomes "san-ji".
- **Spanish** and **German** share the Latin alphabet with English, so the
  conversation agent must wrap every Spanish or German word or phrase in
  guillemets: «Me gusta el café», «Ich trinke gern Kaffee». The marks are
  removed before speaking, and they mean the voice's Spanish or German voice,
  so each voice has one of the two.
- If a text has no marks at all, the app guesses. For Spanish, sentences
  containing ¿ ¡ ñ or accented vowels are read as Spanish. For German, words
  with umlauts or ß and common German words are read as German, together with
  the small words and nouns between and after them, so "In German you say Ich
  liebe dich" switches voices at "Ich". The marks are more reliable, so keep
  them in the agent's instructions.

## Options

| Option | Meaning |
|---|---|
| `piper_host`, `piper_port` | Where the Piper app listens (`core-piper`, `10200`). |
| `gap_ms` | Pause inserted where the language changes, in milliseconds. |
| `debug_logging` | Log at DEBUG level. Each spoken sentence is logged at INFO with its language runs. |
| `voices` | The voices Home Assistant can pick. Each has a `name`, an `english_voice`, and optionally a `japanese_voice` plus one of `spanish_voice` or `german_voice` (Piper voice names, as listed in the Piper app), plus optional `*_speaker` numbers for multi-speaker voices. |

The Japanese voice needs "Japanese support" turned on in the Piper app.
German needs nothing extra. `de_DE-thorsten-medium` is the default because it
is quick; `de_DE-thorsten-high` sounds better if your machine keeps up, and
costs no extra memory when another pipeline already uses it.

## Home Assistant setup

1. Start the app, then add the Wyoming Protocol integration with the app's
   hostname (shown on its Info page, for example `1a2b3c4d-polyglot-tts`) and
   port `10210`. This creates `tts.polyglot`.
2. In an Assist pipeline, choose `tts.polyglot` as text-to-speech, language
   `en_US`, and one of the configured voices (for example `aki`).
3. For Spanish or German, tell the agent in its instructions to wrap all
   Spanish or German in « », for example: "Wrap every German word, phrase or
   sentence in « and », even single words inside an English sentence. The
   voice system uses these marks to switch to a German voice, so never put
   English inside them."

Home Assistant reads the voice list when the Wyoming Protocol entry loads.
After you add or rename a voice, restart the app, then reload the entry
(Settings > Devices & services > Wyoming Protocol > Polyglot TTS > Reload)
so the new voice shows up in the pipeline settings.

Streaming is supported, so replies start playing after the first sentence.

The Piper app keeps 1 voice in memory and loads another whenever the voice
changes, which takes about 1 s on a small PC. Polyglot TTS therefore asks
Piper for all parts in one voice before it switches to the other, across every
sentence that has arrived, and still plays the parts in their original order.
Each batch is logged with its number of parts, voice switches and time.
