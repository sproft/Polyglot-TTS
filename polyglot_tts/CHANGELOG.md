# Changelog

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
