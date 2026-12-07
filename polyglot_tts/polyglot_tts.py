#!/usr/bin/env python3
"""Polyglot TTS: a Wyoming text-to-speech router for mixed-language text.

Each text is split into language runs, every run is synthesized by a
matching Piper voice over the Wyoming protocol, and the audio goes back to
Home Assistant as one stream.

- Japanese runs are found by Unicode script (kana, kanji, CJK punctuation).
- Spanish or German runs are marked by the conversation agent with
  guillemets: «...». The marks mean the voice's Spanish or its German voice,
  so a voice has one of the two.
  If a text carries no marks at all, Spanish is guessed per sentence from
  Spanish-only characters (¿ ¡ ñ or accented vowels), and German per word
  from umlauts, ß and common German words.

Standard library only, so the app image needs nothing beyond Python.
"""

from __future__ import annotations

import argparse
import array
import asyncio
import json
import logging
import re
import signal
import sys
from dataclasses import dataclass, field

__version__ = "1.1.2"

_LOGGER = logging.getLogger("polyglot_tts")

WYOMING_VERSION = "1.8.0"
SAMPLES_PER_CHUNK = 1024
# Piper voices are 16 kHz (x_low, low) or 22.05 kHz (medium, high) mono.
# Everything is sent at 22.05 kHz so one reply keeps one audio format.
OUTPUT_FORMAT = (22050, 2, 1)
PIPER_CONNECT_TIMEOUT = 10.0
PIPER_EVENT_TIMEOUT = 60.0
MAX_STREAM_BUFFER = 300  # characters; flush long run-on text at a soft break
SHUTDOWN_TIMEOUT = 3.0  # seconds open connections get to close on stop

LANG_EN = "en"
LANG_JA = "ja"
LANG_ES = "es"
LANG_DE = "de"


# ---------------------------------------------------------------------------
# Wyoming protocol: one JSON header line, optional JSON data, optional payload
# ---------------------------------------------------------------------------


@dataclass
class Event:
    type: str
    data: dict = field(default_factory=dict)
    payload: bytes | None = None


async def read_event(reader: asyncio.StreamReader) -> Event | None:
    while True:
        line = await reader.readline()
        if not line:
            return None
        if line.strip():
            break
    header = json.loads(line)
    data = dict(header.get("data") or {})
    data_length = header.get("data_length")
    if data_length:
        data.update(json.loads(await reader.readexactly(data_length)))
    payload = None
    payload_length = header.get("payload_length")
    if payload_length:
        payload = await reader.readexactly(payload_length)
    return Event(header["type"], data, payload)


async def write_event(writer: asyncio.StreamWriter, event: Event) -> None:
    header: dict = {"type": event.type, "version": WYOMING_VERSION}
    data_bytes = b""
    if event.data:
        data_bytes = json.dumps(event.data, ensure_ascii=False).encode("utf-8")
        header["data_length"] = len(data_bytes)
    if event.payload:
        header["payload_length"] = len(event.payload)
    writer.write(json.dumps(header, ensure_ascii=False).encode("utf-8") + b"\n")
    if data_bytes:
        writer.write(data_bytes)
    if event.payload:
        writer.write(event.payload)
    await writer.drain()


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


@dataclass
class VoiceRef:
    name: str
    speaker: int | None = None

    @property
    def language(self) -> str:
        # Piper voice names look like "en_US-amy-medium".
        return self.name.split("-", 1)[0]


@dataclass
class RouterVoice:
    name: str
    description: str
    english: VoiceRef
    japanese: VoiceRef | None = None
    spanish: VoiceRef | None = None
    german: VoiceRef | None = None

    def voice_for(self, lang: str) -> VoiceRef:
        if lang == LANG_JA and self.japanese is not None:
            return self.japanese
        if lang == LANG_ES and self.spanish is not None:
            return self.spanish
        if lang == LANG_DE and self.german is not None:
            return self.german
        return self.english

    @property
    def languages(self) -> list[str]:
        langs = [self.english.language]
        for ref in (self.japanese, self.spanish, self.german):
            if ref is not None and ref.language not in langs:
                langs.append(ref.language)
        return langs


@dataclass
class Settings:
    voices: list[RouterVoice]
    piper_host: str = "core-piper"
    piper_port: int = 10200
    port: int = 10210
    gap_ms: int = 120
    debug: bool = False

    def voice(self, name: str | None) -> RouterVoice:
        for voice in self.voices:
            if voice.name == name:
                return voice
        return self.voices[0]


def _voice_ref(name: object, speaker: object) -> VoiceRef | None:
    if name is None or not str(name).strip():
        return None
    spk = None if speaker in (None, "") else int(speaker)  # type: ignore[arg-type]
    return VoiceRef(str(name).strip(), spk)


def settings_from_options(opts: dict) -> Settings:
    voices = []
    for item in opts.get("voices") or []:
        english = _voice_ref(item.get("english_voice"), item.get("english_speaker"))
        if english is None:
            raise ValueError(f"voice {item.get('name')!r} needs an english_voice")
        spanish = _voice_ref(item.get("spanish_voice"), item.get("spanish_speaker"))
        german = _voice_ref(item.get("german_voice"), item.get("german_speaker"))
        if spanish is not None and german is not None:
            raise ValueError(
                f"voice {item.get('name')!r} has a spanish_voice and a german_voice; "
                "« » marks can only mean one language, so set one of them"
            )
        voices.append(
            RouterVoice(
                name=str(item["name"]),
                description=str(item.get("description") or item["name"]),
                english=english,
                japanese=_voice_ref(item.get("japanese_voice"), item.get("japanese_speaker")),
                spanish=spanish,
                german=german,
            )
        )
    if not voices:
        raise ValueError("no voices configured")
    return Settings(
        voices=voices,
        piper_host=str(opts.get("piper_host") or "core-piper"),
        piper_port=int(opts.get("piper_port") or 10200),
        port=int(opts.get("port") or 10210),
        gap_ms=int(opts.get("gap_ms", 120)),
        debug=bool(opts.get("debug_logging", False)),
    )


# ---------------------------------------------------------------------------
# Language routing
# ---------------------------------------------------------------------------

_JA_RANGES = (
    (0x3000, 0x303F),  # CJK symbols and punctuation: 、。「」〜 and the ideographic space
    (0x3040, 0x309F),  # hiragana
    (0x30A0, 0x30FF),  # katakana, including ー and ・
    (0x31F0, 0x31FF),  # katakana phonetic extensions
    (0x3400, 0x4DBF),  # CJK unified ideographs, extension A
    (0x4E00, 0x9FFF),  # CJK unified ideographs
    (0xF900, 0xFAFF),  # CJK compatibility ideographs
    (0xFF00, 0xFFEF),  # full-width ASCII and half-width katakana: ！？（）０-９
)
_JA = "".join(f"{chr(lo)}-{chr(hi)}" for lo, hi in _JA_RANGES)
# Digits right before or between Japanese characters belong to the Japanese
# run (3時, 1時3分), so the Japanese voice reads them; so does ASCII
# punctuation written directly after it (おはよう!).
_JA_RUN = re.compile(f"[0-9]*[{_JA}](?:[{_JA}0-9]*[{_JA}])?[!?.,]*")
_SPANISH_HINT = re.compile(r"[¿¡ñÑáéíóúÁÉÍÓÚü]")
_FALLBACK_SENTENCE = re.compile(r"(?<=[.!?])\s+")

# Unmarked German (fallback only). A word is German if it has an umlaut or ß,
# or is a common German word that is not also an English word. Next to German,
# more words join: an ambiguous word with a German neighbour (Ich bin, das ist
# gut), a capitalized word right after German (a noun: einen Hund), and one
# unknown word between two German words of a sentence (Ich liebe dich), unless
# it is a common English word (du and Sie).
_GERMAN_CHARS = re.compile(r"[äöüßÄÖÜẞ]")
_GERMAN_WORDS = frozenset(
    """
    aber abend auch auf aus bei beim bist bitte brot danke das dass dein deine dem
    der des deutsch dich dir doch dort du ein eine einem einen einer eines es freut
    gehe geht gern gerne gibt gute guten guter gutes habe haben hallo hast haus heute
    hier hund ich ihr immer ist ja jetzt kaffee kann katze kein keine klar komme
    lerne lernen mache machen mein meine mich mir mit morgen muss nach nacht nein
    nicht nichts noch nur oder richtig sagen schon sehr sein sie sind spreche
    sprechen trinke und uns unser verstehe viel viele vielen vom von wann warum
    wasser weil wenn wer wie wiedersehen willkommen wir wird wo wohne zu zum zur
    """.split()
)
_GERMAN_AMBIGUOUS = frozenset("am bin den die er gut hat im".split())
_ENGLISH_WORDS = frozenset(
    """
    a an and are as at be but by for from he i if is it its means not of on or say
    she that the then they this to try we with you your
    """.split()
)
_WORD = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*")
_APOSTROPHE = re.compile(r"['’]")
_SENTENCE_END = re.compile(r"[.!?;\n]")
_TRAILING_PUNCT = re.compile(r"[^\w\s«»]+")
_SPEAKABLE = re.compile(r"[^\W_]")  # any letter or digit, in any script
_MARKDOWN = re.compile(r"[*#`_~]")


@dataclass
class Segment:
    lang: str
    text: str


def split_japanese(text: str) -> list[Segment]:
    segments: list[Segment] = []
    pos = 0
    for match in _JA_RUN.finditer(text):
        if match.start() > pos:
            segments.append(Segment(LANG_EN, text[pos : match.start()]))
        segments.append(Segment(LANG_JA, match.group()))
        pos = match.end()
    if pos < len(text):
        segments.append(Segment(LANG_EN, text[pos:]))
    return segments


def has_marks(text: str) -> bool:
    return "«" in text or "»" in text


def split_marked(text: str, marked_lang: str) -> list[Segment]:
    """« opens a run in marked_lang, » closes it. An unclosed « runs to the
    end; a stray » switches back to English."""
    segments: list[Segment] = []
    buf: list[str] = []
    lang = LANG_EN
    for char in text:
        if char in "«»":
            if buf:
                segments.append(Segment(lang, "".join(buf)))
                buf = []
            lang = marked_lang if char == "«" else LANG_EN
        else:
            buf.append(char)
    if buf:
        segments.append(Segment(lang, "".join(buf)))
    return segments


def split_spanish(text: str) -> list[Segment]:
    if has_marks(text):
        return split_marked(text, LANG_ES)

    # No marks anywhere: guess per sentence.
    return [
        Segment(LANG_ES if _SPANISH_HINT.search(sentence) else LANG_EN, sentence + " ")
        for sentence in _FALLBACK_SENTENCE.split(text)
    ]


def split_german(text: str) -> list[Segment]:
    if has_marks(text):
        return split_marked(text, LANG_DE)
    return guess_german(text)


def _is_german_word(word: str) -> bool:
    if _GERMAN_CHARS.search(word):
        return True
    if len(word) > 1 and word.isupper():
        return False  # an acronym such as MIT
    return _APOSTROPHE.split(word.lower(), maxsplit=1)[0] in _GERMAN_WORDS  # geht's


def guess_german(text: str) -> list[Segment]:
    """Find German runs in text that carries no « » marks."""
    words = list(_WORD.finditer(text))
    german = [_is_german_word(m.group()) for m in words]

    def joined(a: int, b: int) -> bool:
        # No sentence end between words a and b.
        return not _SENTENCE_END.search(text, words[a].end(), words[b].start())

    changed = True
    while changed:
        changed = False
        for k, match in enumerate(words):
            if german[k]:
                continue
            word = match.group()
            prev_de = k > 0 and german[k - 1]
            next_de = k + 1 < len(words) and german[k + 1]
            if word.lower() in _GERMAN_AMBIGUOUS:
                hit = (prev_de and joined(k - 1, k)) or (next_de and joined(k, k + 1))
            else:
                noun = (
                    prev_de
                    and len(word) > 1
                    and word[0].isupper()
                    and not word.isupper()
                    and text[words[k - 1].end() : match.start()].isspace()
                )
                between = (
                    prev_de
                    and next_de
                    and word.lower() not in _ENGLISH_WORDS
                    and joined(k - 1, k + 1)
                )
                hit = noun or between
            if hit:
                german[k] = True
                changed = True

    segments: list[Segment] = []
    pos = 0
    k = 0
    while k < len(words):
        if not german[k]:
            k += 1
            continue
        first = k
        while k + 1 < len(words) and german[k + 1]:
            k += 1
        start = words[first].start()
        end = words[k].end()
        trail = _TRAILING_PUNCT.match(text, end)  # Wie geht es dir?
        if trail:
            end = trail.end()
        if start > pos:
            segments.append(Segment(LANG_EN, text[pos:start]))
        segments.append(Segment(LANG_DE, text[start:end]))
        pos = end
        k += 1
    if pos < len(text):
        segments.append(Segment(LANG_EN, text[pos:]))
    return segments


def merge_segments(segments: list[Segment]) -> list[Segment]:
    """Attach punctuation-only pieces to a neighbour and join same-language runs."""
    out: list[Segment] = []
    lead = ""
    for seg in segments:
        if not seg.text:
            continue
        if not _SPEAKABLE.search(seg.text):
            if out:
                out[-1].text += seg.text
            else:
                lead += seg.text
            continue
        if out and out[-1].lang == seg.lang:
            out[-1].text += seg.text
        else:
            out.append(Segment(seg.lang, lead + seg.text))
            lead = ""
    result = []
    for seg in out:
        text = " ".join(seg.text.split())
        if text:
            result.append(Segment(seg.lang, text))
    return result


def _split_english(segments: list[Segment], splitter) -> list[Segment]:
    return [
        part
        for seg in segments
        for part in (splitter(seg.text) if seg.lang == LANG_EN else [seg])
    ]


def route(text: str, voice: RouterVoice) -> list[Segment]:
    text = _MARKDOWN.sub("", text)
    segments = [Segment(LANG_EN, text)]
    if voice.spanish is not None:
        segments = _split_english(segments, split_spanish)
    elif voice.german is not None:
        segments = _split_english(segments, split_german)
    if voice.japanese is not None:
        segments = _split_english(segments, split_japanese)
    return merge_segments(segments)


# Sentence ends: Japanese terminators end a sentence at once; ASCII ones only
# when whitespace follows (keeps 3.5 and «¿Té?» together); newlines always.
_BOUNDARY = re.compile(r"[。！？]+[」』）)]*|[.!?]+[\"'”’“)\]»]*(?=\s)|\n+")
_SOFT_BREAK = re.compile(r"[,;:、]\s*|\s+")


class SentenceSplitter:
    """Cuts streamed text into sentences without splitting inside «...»."""

    def __init__(self) -> None:
        self.buf = ""

    def add(self, text: str) -> list[str]:
        self.buf += text
        sentences: list[str] = []
        start = 0
        for match in _BOUNDARY.finditer(self.buf):
            end = match.end()
            head = self.buf[:end]
            if head.count("«") > head.count("»"):
                continue
            candidate = self.buf[start:end]
            if _SPEAKABLE.search(candidate):
                sentences.append(candidate)
                start = end
        self.buf = self.buf[start:]
        if len(self.buf) > MAX_STREAM_BUFFER and self.buf.count("«") <= self.buf.count("»"):
            breaks = [m.end() for m in _SOFT_BREAK.finditer(self.buf) if m.end() < len(self.buf)]
            if breaks:
                cut = breaks[-1]
                sentences.append(self.buf[:cut])
                self.buf = self.buf[cut:]
        return sentences

    def finish(self) -> str:
        rest, self.buf = self.buf, ""
        return rest


# ---------------------------------------------------------------------------
# Audio helpers (16-bit PCM)
# ---------------------------------------------------------------------------


def _samples(pcm: bytes) -> array.array:
    samples = array.array("h")
    samples.frombytes(pcm[: len(pcm) - (len(pcm) % 2)])
    if sys.byteorder == "big":
        samples.byteswap()
    return samples


def _to_bytes(samples: array.array) -> bytes:
    if sys.byteorder == "big":
        samples = array.array("h", samples)
        samples.byteswap()
    return samples.tobytes()


def resample(samples: array.array, src_rate: int, dst_rate: int, channels: int) -> array.array:
    frames = len(samples) // channels
    if frames == 0 or src_rate == dst_rate:
        return samples
    out_frames = max(1, round(frames * dst_rate / src_rate))
    step = (frames - 1) / (out_frames - 1) if out_frames > 1 else 0.0
    out = array.array("h", bytes(2 * out_frames * channels))
    for ch in range(channels):
        for i in range(out_frames):
            pos = i * step
            j = int(pos)
            frac = pos - j
            a = samples[j * channels + ch]
            b = samples[min(j + 1, frames - 1) * channels + ch]
            out[i * channels + ch] = int(round(a + (b - a) * frac))
    return out


def convert(pcm: bytes, src: tuple[int, int, int], dst: tuple[int, int, int]) -> bytes:
    """Convert PCM between (rate, width, channels) formats; 16-bit only."""
    if src == dst or not pcm:
        return pcm
    src_rate, src_width, src_channels = src
    dst_rate, dst_width, dst_channels = dst
    if src_width != 2 or dst_width != 2:
        raise ValueError(f"only 16-bit audio is supported, got {src_width} -> {dst_width}")
    samples = _samples(pcm)
    if src_channels != dst_channels:
        if src_channels == 2 and dst_channels == 1:
            samples = array.array(
                "h", ((samples[i] + samples[i + 1]) // 2 for i in range(0, len(samples) - 1, 2))
            )
        elif src_channels == 1 and dst_channels == 2:
            stereo = array.array("h")
            for value in samples:
                stereo.append(value)
                stereo.append(value)
            samples = stereo
        else:
            raise ValueError(f"cannot convert {src_channels} to {dst_channels} channels")
    samples = resample(samples, src_rate, dst_rate, dst_channels)
    return _to_bytes(samples)


class AudioOut:
    """Writes one audio-start, any number of chunks, and one audio-stop."""

    def __init__(self, writer: asyncio.StreamWriter, fmt: tuple[int, int, int] | None = None) -> None:
        self.writer = writer
        self.target = fmt  # keep this format if given (one format per stream)
        self.fmt: tuple[int, int, int] | None = None
        self.timestamp = 0

    async def _start(self, fmt: tuple[int, int, int]) -> None:
        self.fmt = fmt
        rate, width, channels = fmt
        await write_event(
            self.writer,
            Event("audio-start", {"rate": rate, "width": width, "channels": channels, "timestamp": 0}),
        )

    async def add(self, fmt: tuple[int, int, int], pcm: bytes) -> None:
        if not pcm:
            return
        if self.fmt is None:
            await self._start(self.target or fmt)
        assert self.fmt is not None
        await self._write(convert(pcm, fmt, self.fmt))

    async def silence(self, ms: int) -> None:
        if self.fmt is None or ms <= 0:
            return
        rate, width, channels = self.fmt
        await self._write(bytes(int(rate * ms / 1000) * width * channels))

    async def _write(self, pcm: bytes) -> None:
        assert self.fmt is not None
        rate, width, channels = self.fmt
        frame = width * channels
        step = SAMPLES_PER_CHUNK * frame
        for i in range(0, len(pcm), step):
            chunk = pcm[i : i + step]
            await write_event(
                self.writer,
                Event(
                    "audio-chunk",
                    {"rate": rate, "width": width, "channels": channels, "timestamp": self.timestamp},
                    chunk,
                ),
            )
            self.timestamp += (len(chunk) // frame) * 1000 // rate

    async def finish(self) -> None:
        if self.fmt is None:
            # Nothing could be synthesized: send a short silent clip so the
            # client still receives a valid, finished stream.
            await self._start(self.target or (22050, 2, 1))
            await self.silence(100)
        await write_event(self.writer, Event("audio-stop", {"timestamp": self.timestamp}))


# ---------------------------------------------------------------------------
# Piper client
# ---------------------------------------------------------------------------


async def piper_synthesize(
    settings: Settings, text: str, ref: VoiceRef
) -> tuple[tuple[int, int, int], bytes]:
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(settings.piper_host, settings.piper_port),
        PIPER_CONNECT_TIMEOUT,
    )
    try:
        voice: dict = {"name": ref.name}
        if ref.speaker is not None:
            voice["speaker"] = str(ref.speaker)
        await write_event(writer, Event("synthesize", {"text": text, "voice": voice}))
        fmt: tuple[int, int, int] | None = None
        chunks: list[bytes] = []
        while True:
            event = await asyncio.wait_for(read_event(reader), PIPER_EVENT_TIMEOUT)
            if event is None:
                raise ConnectionError("Piper closed the connection")
            if event.type in ("audio-start", "audio-chunk") and fmt is None:
                fmt = (int(event.data["rate"]), int(event.data["width"]), int(event.data["channels"]))
            if event.type == "audio-chunk" and event.payload:
                chunks.append(event.payload)
            elif event.type == "audio-stop":
                break
            elif event.type == "error":
                raise RuntimeError(event.data.get("text") or "Piper reported an error")
        if fmt is None:
            raise RuntimeError("Piper returned no audio")
        return fmt, b"".join(chunks)
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except (ConnectionError, OSError):
            pass


def request_order(voices: list[str]) -> list[int]:
    """Order request indices so each voice's requests come back to back,
    voices in order of first use.

    The Piper app keeps 1 voice in memory and loads another whenever a
    request names a different voice (about 1 s on a small PC), so this costs
    1 load per voice instead of 1 per language switch."""
    groups: dict[str, list[int]] = {}
    for index, name in enumerate(voices):
        groups.setdefault(name, []).append(index)
    return [index for indices in groups.values() for index in indices]


# ---------------------------------------------------------------------------
# Server
# ---------------------------------------------------------------------------


def build_info(settings: Settings) -> dict:
    attribution = {"name": "Polyglot TTS with Piper voices", "url": "https://github.com/OHF-Voice/piper1-gpl"}
    voices = [
        {
            "name": voice.name,
            "attribution": attribution,
            "installed": True,
            "description": voice.description,
            "version": __version__,
            "languages": voice.languages,
            "speakers": None,
        }
        for voice in settings.voices
    ]
    return {
        "asr": [],
        "tts": [
            {
                "name": "polyglot",
                "attribution": attribution,
                "installed": True,
                "description": "Routes mixed-language text to per-language Piper voices",
                "version": __version__,
                "voices": voices,
                "supports_synthesize_streaming": True,
            }
        ],
        "handle": [],
        "intent": [],
        "wake": [],
        "mic": [],
        "snd": [],
    }


class ClientHandler:
    def __init__(
        self, settings: Settings, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self.settings = settings
        self.reader = reader
        self.writer = writer
        self.streaming = False
        self.stream_voice: RouterVoice | None = None
        self.splitter = SentenceSplitter()
        self.queue: asyncio.Queue[str | None] | None = None
        self.worker: asyncio.Task | None = None

    async def run(self) -> None:
        try:
            while True:
                event = await read_event(self.reader)
                if event is None:
                    break
                await self.handle(event)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        except Exception:  # keep the server alive for the next client
            _LOGGER.exception("Error while handling a client")
        finally:
            if self.worker is not None:
                self.worker.cancel()
            self.writer.close()
            try:
                await self.writer.wait_closed()
            except (ConnectionError, OSError):
                pass

    async def handle(self, event: Event) -> None:
        if event.type == "describe":
            await write_event(self.writer, Event("info", build_info(self.settings)))
        elif event.type == "synthesize":
            if self.streaming:
                return  # compatibility copy of text that is already streaming
            voice = self.settings.voice((event.data.get("voice") or {}).get("name"))
            await self.synthesize([event.data.get("text") or ""], voice)
        elif event.type == "synthesize-start":
            if self.worker is not None:
                self.worker.cancel()
            self.streaming = True
            self.stream_voice = self.settings.voice((event.data.get("voice") or {}).get("name"))
            self.splitter = SentenceSplitter()
            self.queue = asyncio.Queue()
            self.worker = asyncio.create_task(self.stream_worker(self.queue, self.stream_voice))
        elif event.type == "synthesize-chunk":
            if self.streaming and self.queue is not None:
                for sentence in self.splitter.add(event.data.get("text") or ""):
                    self.queue.put_nowait(sentence)
        elif event.type == "synthesize-stop":
            if self.streaming and self.queue is not None and self.worker is not None:
                rest = self.splitter.finish()
                if rest.strip():
                    self.queue.put_nowait(rest)
                self.queue.put_nowait(None)
                worker, self.worker, self.queue = self.worker, None, None
                await worker
            self.streaming = False
            await write_event(self.writer, Event("synthesize-stopped"))

    async def stream_worker(self, queue: asyncio.Queue[str | None], voice: RouterVoice) -> None:
        """Speak streamed sentences in batches: every sentence that has
        arrived while the previous batch was spoken goes into the next one."""
        done = False
        while not done:
            batch = [await queue.get()]
            while not queue.empty():
                batch.append(queue.get_nowait())
            if None in batch:  # synthesize-stop
                done = True
                batch = batch[: batch.index(None)]
            if batch:
                await self.synthesize([text for text in batch if text is not None], voice)

    async def synthesize(self, texts: list[str], voice: RouterVoice) -> None:
        """Speak each text as its own audio stream, in order.

        Piper is asked for all parts in one voice before the next voice,
        starting with the voice of the first part, and every part is written
        out as soon as its turn comes."""
        units = [segments for segments in (route(text, voice) for text in texts) if segments]
        if not units:
            return
        for segments in units:
            _LOGGER.info(
                "[%s] %s", voice.name, " | ".join(f"{seg.lang}: {seg.text}" for seg in segments)
            )
        play = [(u, s) for u, segments in enumerate(units) for s in range(len(segments))]
        refs = {key: voice.voice_for(units[key[0]][key[1]].lang) for key in play}
        order = [play[i] for i in request_order([refs[key].name for key in play])]

        loop = asyncio.get_running_loop()
        started = loop.time()
        outs = [AudioOut(self.writer, OUTPUT_FORMAT) for _ in units]
        previous: list[str | None] = [None] * len(units)
        results: dict[tuple[int, int], tuple[tuple[int, int, int], bytes] | Exception] = {}
        next_play = 0
        for key in order:
            part = units[key[0]][key[1]]
            try:
                results[key] = await piper_synthesize(self.settings, part.text, refs[key])
            except Exception as err:  # noqa: BLE001 - log and keep speaking
                results[key] = err
            # Write out every part whose turn has come.
            while next_play < len(play) and play[next_play] in results:
                u, s = play[next_play]
                part, result = units[u][s], results.pop((u, s))
                if isinstance(result, Exception):
                    _LOGGER.warning(
                        "Piper failed on %s segment %r (%s): %s",
                        part.lang,
                        part.text,
                        refs[(u, s)].name,
                        result,
                    )
                else:
                    if previous[u] is not None and previous[u] != part.lang:
                        await outs[u].silence(self.settings.gap_ms)
                    await outs[u].add(*result)
                    previous[u] = part.lang
                if s == len(units[u]) - 1:
                    await outs[u].finish()
                next_play += 1
        switches = sum(refs[a].name != refs[b].name for a, b in zip(order, order[1:]))
        _LOGGER.info(
            "[%s] %d parts, voice switches: %d, %.1f s",
            voice.name,
            len(play),
            switches,
            loop.time() - started,
        )


async def serve(settings: Settings) -> None:
    clients: set[asyncio.StreamWriter] = set()

    async def on_client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        clients.add(writer)
        try:
            await ClientHandler(settings, reader, writer).run()
        finally:
            clients.discard(writer)

    try:
        # All interfaces, IPv4 and IPv6 (the Supervisor network has both).
        server = await asyncio.start_server(on_client, host=None, port=settings.port, limit=1 << 20)
    except OSError:
        server = await asyncio.start_server(on_client, host="0.0.0.0", port=settings.port, limit=1 << 20)

    # Supervisor stops the app with SIGTERM. Stop listening, close open
    # connections and return, so the process exits with code 0.
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass  # no signal handlers on Windows or outside the main thread

    _LOGGER.info(
        "Ready on port %s, using Piper at %s:%s", settings.port, settings.piper_host, settings.piper_port
    )
    await stop.wait()
    _LOGGER.info("Stopping")
    server.close()
    for writer in list(clients):
        writer.close()
    try:
        await asyncio.wait_for(server.wait_closed(), SHUTDOWN_TIMEOUT)
    except asyncio.TimeoutError:
        pass  # a synthesis still running is cancelled when the loop ends
    _LOGGER.info("Stopped")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--options", default="/data/options.json", help="App options (JSON)")
    parser.add_argument("--debug", action="store_true", help="Log at DEBUG level")
    args = parser.parse_args()

    with open(args.options, encoding="utf-8") as handle:
        settings = settings_from_options(json.load(handle))

    logging.basicConfig(
        level=logging.DEBUG if (args.debug or settings.debug) else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    for voice in settings.voices:
        _LOGGER.info(
            "Voice %s: en=%s ja=%s es=%s de=%s",
            voice.name,
            voice.english.name,
            voice.japanese.name if voice.japanese else "-",
            voice.spanish.name if voice.spanish else "-",
            voice.german.name if voice.german else "-",
        )
    asyncio.run(serve(settings))


if __name__ == "__main__":
    main()
