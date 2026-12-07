# Changelog

## 1.1.2 (2026-12-07)

- Fewer voice loads in Piper. The Piper app keeps 1 voice in memory and loads
  another whenever a request names a different voice, about 1 s each on a
  small PC. The router now asks for all parts in one voice before it
  switches, across every streamed sentence that has arrived, and still plays
  them in order. A typical teacher reply needs about 2 voice loads instead of
  1 per language change.
- Logs 1 line per batch with its parts, voice switches and time.

## 1.1.1 (2026-12-07)

- Stops cleanly on SIGTERM: the app closes its port and any open
  connections and exits with code 0, so Supervisor no longer warns that it
  "did not handle SIGTERM" when the app stops, restarts or updates.

## 1.1.0 (2026-12-07)

- German: a voice can now pair its English voice with a `german_voice` (and
  optional `german_speaker`). The agent marks German with « », as for Spanish.
- Unmarked German is guessed per word from umlauts, ß and common German
  words, plus the small words and nouns next to them, so a forgotten mark no
  longer sends a German sentence to the English voice.
- A voice with both a `spanish_voice` and a `german_voice` is rejected at
  start, because « » can only mean one language.
- New default voice `lukas`: `en_US-ryan-medium` + `de_DE-thorsten-medium`.
  If you never changed the voice list, the update adds `lukas` by itself;
  otherwise add it under Configuration and restart the app. Then reload the
  Wyoming Protocol entry so Home Assistant lists the new voice.
- A German closing quote (“) after a sentence end now ends the sentence when
  streaming.

## 1.0.0 (2026-12-07)

First stable release.

- Speaks mixed English/Japanese replies (Japanese found by script) and
  English/Spanish replies (Spanish marked with « ») with a native Piper voice
  per language.
- Returns 1 audio stream per reply at 22.05 kHz, with a configurable pause at
  each language switch (`gap_ms`).
- Supports Wyoming streaming, so playback starts after the first sentence.
- Configurable voice pairs, with optional speaker numbers for multi-speaker
  voices.
- Standard-library Python only; uses about 20 MB of RAM.

## 0.1.0 (2026-12-07)

- First test version.
