# Polyglot TTS for Home Assistant

A Home Assistant app repository with one app, **Polyglot TTS**: a Wyoming
text-to-speech router for language-teacher assistants. It splits mixed
English/Japanese, English/Spanish and English/German replies into language
runs, has the Piper app speak each run with a native voice, and returns one
audio stream.

Without it, a single Piper voice reads Japanese as "Japanese letter" /
"Chinese letter" and Spanish or German with English pronunciation.

## Install

1. Settings > Apps > App store > Repositories: add
   `https://github.com/sproft/Polyglot-TTS`.
2. Install **Polyglot TTS** and start it.
3. Add the Wyoming Protocol integration with the app's hostname and port
   `10210`, then pick `tts.polyglot` in an Assist pipeline.

Details are in [polyglot_tts/DOCS.md](polyglot_tts/DOCS.md).

## Development

Standard-library Python only. Run the tests with:

    python3 -m unittest tests.test_polyglot -v
    python3 scripts/e2e.py

## License

MIT, see [LICENSE](LICENSE). Piper and its voices are separate projects with
their own licenses. This repository ships no voices; the Piper app downloads
them, and some are licensed for non-commercial use only, so check a voice's
model card before using it commercially.
