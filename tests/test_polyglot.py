"""Tests for Polyglot TTS: routing, sentence splitting, audio, and the
Wyoming conversation with a mock Piper server."""

import array
import asyncio
import json
import random
import signal
import socket
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "polyglot_tts"))
import polyglot_tts as pt  # noqa: E402

AMY = "en_US-amy-medium"
RYAN = "en_US-ryan-medium"
JA = "ja_JP-hi_fi_captain-medium"
ES = "es_ES-davefx-medium"
DE = "de_DE-thorsten-high"
# The mock Piper answers with a constant tone at a level that tells the voice.
AMPS = {AMY: 1000, RYAN: 1100, JA: 2000, ES: 3000, DE: 4000}

OPTIONS = {
    "piper_host": "127.0.0.1",
    "piper_port": 0,  # set per test
    "port": 0,
    "gap_ms": 120,
    "voices": [
        {"name": "aki", "description": "Aki", "english_voice": AMY, "japanese_voice": JA},
        {"name": "mateo", "description": "Mateo", "english_voice": RYAN, "spanish_voice": ES},
        {"name": "lukas", "description": "Lukas", "english_voice": RYAN, "german_voice": DE},
    ],
}

# The reply the Japanese Teacher actually produced in the live test.
AKI_REPLY = (
    "Good morning in Japanese is おはようございます。That means: good morning. "
    "The ございます at the end makes it polite, which is perfect for neighbors, while "
    "with family or close friends you can simply say おはよう。毎朝、隣の人に会いますか。"
    "That means: do you see your neighbor every morning?"
)
MATEO_REPLY = (
    "«Me gusta el café.» That means: I like coffee. Remember that «gustar» works "
    "differently from 'like' in English. «¿Te gusta el té?» Do you like tea?"
)
LUKAS_REPLY = (
    "«Ich trinke gern Kaffee.» That means: I like to drink coffee. The word «gern» "
    "turns a verb into something you enjoy. «Trinkst du gern Tee?» Do you like to drink tea?"
)


def settings(**overrides):
    opts = dict(OPTIONS, **overrides)
    return pt.settings_from_options(opts)


def pairs(segments):
    return [(s.lang, s.text) for s in segments]


class Sink:
    """Stands in for a StreamWriter and keeps what is written."""

    def __init__(self):
        self.buf = b""

    def write(self, data):
        self.buf += data

    async def drain(self):
        pass


async def parse_events(data):
    reader = asyncio.StreamReader()
    reader.feed_data(data)
    reader.feed_eof()
    events = []
    while (event := await pt.read_event(reader)) is not None:
        events.append(event)
    return events


def audio_streams(events):
    """The audio chunks of each audio-start ... audio-stop stream, in order."""
    streams, current = [], None
    for event in events:
        if event.type == "audio-start":
            current = []
        elif event.type == "audio-chunk":
            current.append(event)
        elif event.type == "audio-stop":
            streams.append(current)
            current = None
    return streams


def levels(chunks):
    """The tone levels heard in order (0 is a pause), from audio chunks."""
    samples = array.array("h")
    for event in chunks:
        if event.type == "audio-chunk":
            samples.frombytes(event.payload)
    out = []
    for value in samples:
        if not out or out[-1] != value:
            out.append(value)
    return out


class RequestOrderTests(unittest.TestCase):
    def test_groups_voices_in_order_of_first_use(self):
        self.assertEqual(pt.request_order(["en", "de", "en", "de", "en"]), [0, 2, 4, 1, 3])
        self.assertEqual(pt.request_order(["de", "en", "en", "de"]), [0, 3, 1, 2])
        self.assertEqual(pt.request_order(["en", "en"]), [0, 1])
        self.assertEqual(pt.request_order([]), [])


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.s = settings()
        self.aki = self.s.voice("aki")
        self.mateo = self.s.voice("mateo")
        self.lukas = self.s.voice("lukas")

    def test_japanese_teacher_reply(self):
        self.assertEqual(
            pairs(pt.route(AKI_REPLY, self.aki)),
            [
                ("en", "Good morning in Japanese is"),
                ("ja", "おはようございます。"),
                ("en", "That means: good morning. The"),
                ("ja", "ございます"),
                (
                    "en",
                    "at the end makes it polite, which is perfect for neighbors, while with "
                    "family or close friends you can simply say",
                ),
                ("ja", "おはよう。毎朝、隣の人に会いますか。"),
                ("en", "That means: do you see your neighbor every morning?"),
            ],
        )

    def test_spanish_marked(self):
        self.assertEqual(
            pairs(pt.route(MATEO_REPLY, self.mateo)),
            [
                ("es", "Me gusta el café."),
                ("en", "That means: I like coffee. Remember that"),
                ("es", "gustar"),
                ("en", "works differently from 'like' in English."),
                ("es", "¿Te gusta el té?"),
                ("en", "Do you like tea?"),
            ],
        )

    def test_spanish_unclosed_mark_runs_to_end(self):
        self.assertEqual(
            pairs(pt.route("Say «hasta luego", self.mateo)),
            [("en", "Say"), ("es", "hasta luego")],
        )

    def test_spanish_fallback_without_marks(self):
        self.assertEqual(
            pairs(pt.route("Hola, ¿cómo estás? That means, hello, how are you?", self.mateo)),
            [("es", "Hola, ¿cómo estás?"), ("en", "That means, hello, how are you?")],
        )

    def test_digits_join_japanese(self):
        self.assertEqual(
            pairs(pt.route("3時に会いましょう。See you at 3.", self.aki)),
            [("ja", "3時に会いましょう。"), ("en", "See you at 3.")],
        )

    def test_ascii_punctuation_sticks_to_japanese(self):
        self.assertEqual(pairs(pt.route("おはよう! Hi", self.aki)), [("ja", "おはよう!"), ("en", "Hi")])

    def test_markdown_removed(self):
        self.assertEqual(pairs(pt.route("**Bold** text", self.aki)), [("en", "Bold text")])

    def test_japanese_voice_does_not_split_spanish(self):
        # The Japanese teacher has no Spanish voice, so guillemets are left alone
        # for English (they carry no letters and get merged).
        self.assertEqual(pairs(pt.route("Say «hola»", self.aki)), [("en", "Say «hola»")])

    def test_german_marked(self):
        self.assertEqual(
            pairs(pt.route(LUKAS_REPLY, self.lukas)),
            [
                ("de", "Ich trinke gern Kaffee."),
                ("en", "That means: I like to drink coffee. The word"),
                ("de", "gern"),
                ("en", "turns a verb into something you enjoy."),
                ("de", "Trinkst du gern Tee?"),
                ("en", "Do you like to drink tea?"),
            ],
        )

    def test_german_marks_win_over_guessing(self):
        # With marks present, unmarked German stays English, as with Spanish.
        self.assertEqual(
            pairs(pt.route("«Hallo!» Then say danke.", self.lukas)),
            [("de", "Hallo!"), ("en", "Then say danke.")],
        )

    def test_german_fallback(self):
        cases = {
            "In German, you say Ich liebe dich. It means I love you.": [
                ("en", "In German, you say"),
                ("de", "Ich liebe dich."),
                ("en", "It means I love you."),
            ],
            "Guten Morgen! Wie geht es dir heute? That means good morning.": [
                ("de", "Guten Morgen! Wie geht es dir heute?"),
                ("en", "That means good morning."),
            ],
            "Ich habe einen Hund und eine Katze.": [("de", "Ich habe einen Hund und eine Katze.")],
            "Er ist im Garten.": [("de", "Er ist im Garten.")],
            "Ich bin Lehrer.": [("de", "Ich bin Lehrer.")],
            "Wie geht's? Great question.": [("de", "Wie geht's?"), ("en", "Great question.")],
            "The word über means over.": [
                ("en", "The word"),
                ("de", "über"),
                ("en", "means over."),
            ],
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(pairs(pt.route(text, self.lukas)), expected)

    def test_german_fallback_leaves_english_alone(self):
        cases = {
            "Great job! Let's practice greetings now.": [
                ("en", "Great job! Let's practice greetings now.")
            ],
            "MIT has a German course.": [("en", "MIT has a German course.")],
            "The word ich in German means I.": [
                ("en", "The word"),
                ("de", "ich"),
                ("en", "in German means I."),
            ],
            "Do you know the difference between du and Sie?": [
                ("en", "Do you know the difference between"),
                ("de", "du"),
                ("en", "and"),
                ("de", "Sie?"),
            ],
            "Hallo! I am Lukas, your German teacher.": [
                ("de", "Hallo!"),
                ("en", "I am Lukas, your German teacher."),
            ],
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(pairs(pt.route(text, self.lukas)), expected)

    def test_german_voice_leaves_spanish_to_english(self):
        # Lukas has no Spanish voice, so ¿ and accents mean nothing to him.
        self.assertEqual(pairs(pt.route("¿Qué tal? Fine.", self.lukas)), [("en", "¿Qué tal? Fine.")])

    def test_voice_languages(self):
        self.assertEqual(self.aki.languages, ["en_US", "ja_JP"])
        self.assertEqual(self.mateo.languages, ["en_US", "es_ES"])
        self.assertEqual(self.lukas.languages, ["en_US", "de_DE"])

    def test_unknown_voice_falls_back_to_first(self):
        self.assertEqual(self.s.voice("nope").name, "aki")
        self.assertEqual(self.s.voice(None).name, "aki")


class SplitterTests(unittest.TestCase):
    @staticmethod
    def stream(text, seed=1):
        rng = random.Random(seed)
        splitter = pt.SentenceSplitter()
        sentences = []
        i = 0
        while i < len(text):
            n = rng.randint(1, 7)
            sentences += splitter.add(text[i : i + n])
            i += n
        rest = splitter.finish()
        if rest.strip():
            sentences.append(rest)
        return [s.strip() for s in sentences]

    def test_japanese_reply_sentences(self):
        for seed in range(20):
            self.assertEqual(
                self.stream(AKI_REPLY, seed),
                [
                    "Good morning in Japanese is おはようございます。",
                    "That means: good morning.",
                    "The ございます at the end makes it polite, which is perfect for neighbors, "
                    "while with family or close friends you can simply say おはよう。",
                    "毎朝、隣の人に会いますか。",
                    "That means: do you see your neighbor every morning?",
                ],
            )

    def test_no_split_inside_guillemets(self):
        text = "«Hola. ¿Cómo estás?» That means hello. «Bien.» Good."
        for seed in range(20):
            self.assertEqual(
                self.stream(text, seed),
                ["«Hola. ¿Cómo estás?»", "That means hello.", "«Bien.»", "Good."],
            )

    def test_german_closing_quote_ends_sentence(self):
        self.assertEqual(
            self.stream("Er sagt „Hallo.“ Then he leaves."),
            ["Er sagt „Hallo.“", "Then he leaves."],
        )

    def test_decimal_numbers_stay_together(self):
        self.assertEqual(self.stream("It costs 3.50 euros. Okay."), ["It costs 3.50 euros.", "Okay."])

    def test_long_run_on_text_is_flushed(self):
        text = ", ".join(["word"] * 120)  # about 700 characters, no sentence end
        sentences = self.stream(text)
        self.assertGreater(len(sentences), 1)
        self.assertEqual(" ".join(sentences).replace(" ,", ","), text)


class AudioTests(unittest.TestCase):
    def test_resample_length(self):
        src = array.array("h", range(-8000, 8000))  # 16000 frames
        out = pt.resample(src, 16000, 22050, 1)
        self.assertEqual(len(out), 22050)
        self.assertEqual(out[0], src[0])
        self.assertEqual(out[-1], src[-1])

    def test_convert_stereo_to_mono(self):
        pcm = array.array("h", [100, 300, -100, -300]).tobytes()
        mono = array.array("h")
        mono.frombytes(pt.convert(pcm, (22050, 2, 2), (22050, 2, 1)))
        self.assertEqual(list(mono), [200, -200])

    def test_wire_roundtrip(self):
        async def run():
            reader = asyncio.StreamReader()

            class Sink:
                def __init__(self):
                    self.buf = b""

                def write(self, data):
                    self.buf += data

                async def drain(self):
                    pass

            sink = Sink()
            event = pt.Event("audio-chunk", {"rate": 22050, "width": 2, "channels": 1, "text": "日本語"}, b"\x01\x02" * 5)
            await pt.write_event(sink, event)
            reader.feed_data(sink.buf)
            reader.feed_eof()
            back = await pt.read_event(reader)
            self.assertEqual(back.type, "audio-chunk")
            self.assertEqual(back.data["text"], "日本語")
            self.assertEqual(back.payload, b"\x01\x02" * 5)
            self.assertIsNone(await pt.read_event(reader))

        asyncio.run(run())


class MockPiper:
    """Answers synthesize with a tone whose length follows the text length."""

    def __init__(self, rates=None, fail=()):
        self.rates = rates or {}
        self.fail = set(fail)
        self.requests = []

    def rate(self, voice):
        return self.rates.get(voice, 22050)

    async def handle(self, reader, writer):
        event = await pt.read_event(reader)
        if event and event.type == "synthesize":
            voice = event.data["voice"]["name"]
            text = event.data["text"]
            self.requests.append((voice, text))
            await asyncio.sleep(0.01 * random.random())  # vary finishing order
            if voice in self.fail:
                await pt.write_event(writer, pt.Event("error", {"text": "voice not found"}))
            else:
                rate = self.rate(voice)
                frames = rate * len(text) // 50  # 20 ms per character
                pcm = array.array("h", [AMPS.get(voice, 1000)] * frames).tobytes()
                fmt = {"rate": rate, "width": 2, "channels": 1}
                await pt.write_event(writer, pt.Event("audio-start", dict(fmt)))
                for i in range(0, len(pcm), 4096):
                    await pt.write_event(writer, pt.Event("audio-chunk", dict(fmt), pcm[i : i + 4096]))
                await pt.write_event(writer, pt.Event("audio-stop", {}))
        writer.close()


class ServerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.piper = MockPiper(rates={JA: 16000})
        self.piper_server = await asyncio.start_server(self.piper.handle, "127.0.0.1", 0)
        piper_port = self.piper_server.sockets[0].getsockname()[1]
        self.s = settings(piper_port=piper_port)

        async def on_client(reader, writer):
            await pt.ClientHandler(self.s, reader, writer).run()

        self.router = await asyncio.start_server(on_client, "127.0.0.1", 0)
        self.port = self.router.sockets[0].getsockname()[1]

    async def asyncTearDown(self):
        for server in (self.router, self.piper_server):
            server.close()
            await server.wait_closed()

    async def connect(self):
        return await asyncio.open_connection("127.0.0.1", self.port)

    async def collect(self, reader, until):
        events = []
        while True:
            event = await asyncio.wait_for(pt.read_event(reader), 10)
            self.assertIsNotNone(event, "router closed the connection early")
            events.append(event)
            if event.type == until:
                return events

    async def test_describe(self):
        reader, writer = await self.connect()
        await pt.write_event(writer, pt.Event("describe"))
        info = (await self.collect(reader, "info"))[-1].data
        writer.close()
        tts = info["tts"][0]
        self.assertEqual(tts["name"], "polyglot")
        self.assertTrue(tts["supports_synthesize_streaming"])
        self.assertEqual([v["name"] for v in tts["voices"]], ["aki", "mateo", "lukas"])
        self.assertEqual(tts["voices"][0]["languages"], ["en_US", "ja_JP"])
        self.assertEqual(tts["voices"][2]["languages"], ["en_US", "de_DE"])
        for key in ("attribution", "installed", "description", "version"):
            self.assertIn(key, tts)
            self.assertIn(key, tts["voices"][0])

    async def test_synthesize_single_stream(self):
        reader, writer = await self.connect()
        await pt.write_event(writer, pt.Event("synthesize", {"text": AKI_REPLY, "voice": {"name": "aki"}}))
        events = await self.collect(reader, "audio-stop")
        writer.close()

        types = [e.type for e in events]
        self.assertEqual(types.count("audio-start"), 1)
        self.assertEqual(types[0], "audio-start")
        chunks = [e for e in events if e.type == "audio-chunk"]
        self.assertTrue(all(c.data["rate"] == 22050 for c in chunks))

        expected = pt.route(AKI_REPLY, self.s.voice("aki"))
        self.assertEqual(
            sorted(self.piper.requests),
            sorted((JA if seg.lang == "ja" else AMY, seg.text) for seg in expected),
        )
        # Total audio: every segment (Japanese resampled to 22050 Hz) plus a
        # 120 ms pause at each language change.
        frames = sum(len(c.payload) // 2 for c in chunks)
        seg_frames = sum(22050 * len(seg.text) // 50 for seg in expected)
        gaps = 120 * 22050 // 1000 * (len(expected) - 1)
        self.assertAlmostEqual(frames, seg_frames + gaps, delta=len(expected) * 2)

    async def test_streaming(self):
        reader, writer = await self.connect()
        await pt.write_event(writer, pt.Event("synthesize-start", {"voice": {"name": "mateo"}}))
        rng = random.Random(7)
        i = 0
        while i < len(MATEO_REPLY):
            n = rng.randint(1, 6)
            await pt.write_event(writer, pt.Event("synthesize-chunk", {"text": MATEO_REPLY[i : i + n]}))
            i += n
        # Compatibility copy that a streaming client may send: must be ignored.
        await pt.write_event(writer, pt.Event("synthesize", {"text": MATEO_REPLY, "voice": {"name": "mateo"}}))
        await pt.write_event(writer, pt.Event("synthesize-stop"))
        events = await self.collect(reader, "synthesize-stopped")
        writer.close()

        types = [e.type for e in events]
        self.assertEqual(types.count("audio-start"), 5)  # one per sentence
        self.assertEqual(types.count("audio-stop"), 5)
        self.assertEqual(types[-1], "synthesize-stopped")
        self.assertEqual(
            sorted(self.piper.requests),
            sorted(
                [
                    (ES, "Me gusta el café."),
                    (RYAN, "That means: I like coffee."),
                    (RYAN, "Remember that"),
                    (ES, "gustar"),
                    (RYAN, "works differently from 'like' in English."),
                    (ES, "¿Te gusta el té?"),
                    (RYAN, "Do you like tea?"),
                ]
            ),
        )

    async def test_streaming_german(self):
        reader, writer = await self.connect()
        await pt.write_event(writer, pt.Event("synthesize-start", {"voice": {"name": "lukas"}}))
        rng = random.Random(11)
        i = 0
        while i < len(LUKAS_REPLY):
            n = rng.randint(1, 6)
            await pt.write_event(writer, pt.Event("synthesize-chunk", {"text": LUKAS_REPLY[i : i + n]}))
            i += n
        await pt.write_event(writer, pt.Event("synthesize-stop"))
        events = await self.collect(reader, "synthesize-stopped")
        writer.close()

        types = [e.type for e in events]
        self.assertEqual(types.count("audio-start"), 5)  # one per sentence
        self.assertEqual(
            sorted(self.piper.requests),
            sorted(
                [
                    (DE, "Ich trinke gern Kaffee."),
                    (RYAN, "That means: I like to drink coffee."),
                    (RYAN, "The word"),
                    (DE, "gern"),
                    (RYAN, "turns a verb into something you enjoy."),
                    (DE, "Trinkst du gern Tee?"),
                    (RYAN, "Do you like to drink tea?"),
                ]
            ),
        )
        # However the sentences were batched, they play in the original order.
        self.assertEqual(
            [levels(chunks) for chunks in audio_streams(events)],
            [
                [AMPS[DE]],
                [AMPS[RYAN]],
                [AMPS[RYAN], 0, AMPS[DE], 0, AMPS[RYAN]],
                [AMPS[DE]],
                [AMPS[RYAN]],
            ],
        )

    async def test_requests_grouped_by_voice(self):
        text = "«Hola» means hello, and «adiós» means goodbye."
        reader, writer = await self.connect()
        await pt.write_event(writer, pt.Event("synthesize", {"text": text, "voice": {"name": "mateo"}}))
        events = await self.collect(reader, "audio-stop")
        writer.close()
        # Piper keeps 1 voice loaded, so both Spanish parts are requested first ...
        self.assertEqual(
            self.piper.requests,
            [(ES, "Hola"), (ES, "adiós"), (RYAN, "means hello, and"), (RYAN, "means goodbye.")],
        )
        # ... and the audio still plays in the original order, pausing at each switch.
        self.assertEqual(
            levels(events), [AMPS[ES], 0, AMPS[RYAN], 0, AMPS[ES], 0, AMPS[RYAN]]
        )

    async def test_batch_groups_across_sentences(self):
        # A batch is every streamed sentence that arrived while the last one was
        # spoken; each voice is requested once for the whole batch.
        sink = Sink()
        handler = pt.ClientHandler(self.s, None, sink)
        sentences = [
            "«Ich trinke gern Kaffee.»",
            "That means: I like to drink coffee.",
            "The word «gern» turns a verb into something you enjoy.",
            "«Trinkst du gern Tee?»",
            "Do you like to drink tea?",
        ]
        with self.assertLogs("polyglot_tts", level="INFO") as logs:
            await handler.synthesize(sentences, self.s.voice("lukas"))
        self.assertEqual(
            self.piper.requests,
            [
                (DE, "Ich trinke gern Kaffee."),
                (DE, "gern"),
                (DE, "Trinkst du gern Tee?"),
                (RYAN, "That means: I like to drink coffee."),
                (RYAN, "The word"),
                (RYAN, "turns a verb into something you enjoy."),
                (RYAN, "Do you like to drink tea?"),
            ],
        )
        self.assertTrue(any("7 parts, voice switches: 1" in line for line in logs.output))
        # Each sentence is still its own audio stream, in the original order.
        streams = audio_streams(await parse_events(sink.buf))
        self.assertEqual(
            [levels(chunks) for chunks in streams],
            [
                [AMPS[DE]],
                [AMPS[RYAN]],
                [AMPS[RYAN], 0, AMPS[DE], 0, AMPS[RYAN]],
                [AMPS[DE]],
                [AMPS[RYAN]],
            ],
        )

    async def test_failed_voice_still_finishes(self):
        self.piper.fail.add(JA)
        reader, writer = await self.connect()
        await pt.write_event(writer, pt.Event("synthesize", {"text": "Hello おはよう", "voice": {"name": "aki"}}))
        with self.assertLogs("polyglot_tts", level="WARNING"):
            events = await self.collect(reader, "audio-stop")
        writer.close()
        self.assertEqual([e.type for e in events].count("audio-start"), 1)
        self.assertTrue(any(e.type == "audio-chunk" for e in events))

    async def test_piper_down_gives_silent_clip(self):
        self.s.piper_port = 1  # nothing listens there
        reader, writer = await self.connect()
        await pt.write_event(writer, pt.Event("synthesize", {"text": "Hello", "voice": {"name": "aki"}}))
        with self.assertLogs("polyglot_tts", level="WARNING"):
            events = await self.collect(reader, "audio-stop")
        writer.close()
        self.assertEqual([e.type for e in events][0], "audio-start")

    async def test_japanese_first_keeps_output_format(self):
        # The mock Japanese voice is 16 kHz; output must still be 22.05 kHz.
        reader, writer = await self.connect()
        await pt.write_event(writer, pt.Event("synthesize", {"text": "おはよう。Good morning.", "voice": {"name": "aki"}}))
        events = await self.collect(reader, "audio-stop")
        writer.close()
        rates = {e.data["rate"] for e in events if e.type in ("audio-start", "audio-chunk")}
        self.assertEqual(rates, {22050})

    async def test_two_requests_on_one_connection(self):
        reader, writer = await self.connect()
        for text in ("First one.", "Second おはよう。"):
            await pt.write_event(writer, pt.Event("synthesize", {"text": text, "voice": {"name": "aki"}}))
            await self.collect(reader, "audio-stop")
        await pt.write_event(writer, pt.Event("describe"))
        await self.collect(reader, "info")
        writer.close()


class ShutdownTests(unittest.IsolatedAsyncioTestCase):
    @unittest.skipIf(sys.platform == "win32", "needs POSIX signals")
    async def test_sigterm_exits_cleanly(self):
        # Supervisor stops the app with SIGTERM, possibly while Home Assistant
        # still holds a connection open; the router must exit with code 0.
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump(dict(OPTIONS, piper_port=9, port=port), handle)
        self.addCleanup(Path(handle.name).unlink)
        script = Path(__file__).resolve().parents[1] / "polyglot_tts" / "polyglot_tts.py"
        proc = await asyncio.create_subprocess_exec(
            sys.executable, str(script), "--options", handle.name, stderr=asyncio.subprocess.PIPE
        )
        log = ""
        while "Ready" not in log:
            line = await asyncio.wait_for(proc.stderr.readline(), 10)
            self.assertTrue(line, "router exited before it was ready")
            log += line.decode()

        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        await asyncio.sleep(0.2)  # let the router register the idle connection
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(await asyncio.wait_for(proc.wait(), 10), 0)
        self.assertEqual(await asyncio.wait_for(reader.read(), 5), b"")  # closed by the router
        writer.close()
        log += (await proc.stderr.read()).decode()
        self.assertIn("Stopped", log)


class OptionsTests(unittest.TestCase):
    def test_config_defaults_load(self):
        # The defaults in config.yaml must parse into valid settings.
        text = (Path(__file__).resolve().parents[1] / "polyglot_tts" / "config.yaml").read_text()
        self.assertIn("japanese_voice: ja_JP-hi_fi_captain-medium", text)
        self.assertIn("spanish_voice: es_ES-davefx-medium", text)
        self.assertIn("german_voice: de_DE-thorsten-medium", text)
        self.assertIn("german_voice: str?", text)
        self.assertIn(f'version: "{pt.__version__}"', text)

    def test_missing_english_voice_rejected(self):
        with self.assertRaises(ValueError):
            pt.settings_from_options({"voices": [{"name": "x", "japanese_voice": JA}]})

    def test_spanish_and_german_together_rejected(self):
        with self.assertRaises(ValueError):
            pt.settings_from_options(
                {"voices": [{"name": "x", "english_voice": AMY, "spanish_voice": ES, "german_voice": DE}]}
            )

    def test_german_with_japanese_allowed(self):
        s = pt.settings_from_options(
            {"voices": [{"name": "x", "english_voice": AMY, "japanese_voice": JA, "german_voice": DE}]}
        )
        self.assertEqual(
            pairs(pt.route("«Danke!» おはよう。 Okay.", s.voices[0])),
            [("de", "Danke!"), ("ja", "おはよう。"), ("en", "Okay.")],
        )

    def test_speaker_parsing(self):
        s = pt.settings_from_options(
            {"voices": [{"name": "x", "english_voice": AMY, "english_speaker": 3, "spanish_voice": ES}]}
        )
        self.assertEqual(s.voices[0].english.speaker, 3)
        self.assertIsNone(s.voices[0].spanish.speaker)
        s = pt.settings_from_options(
            {"voices": [{"name": "y", "english_voice": AMY, "german_voice": "de_DE-mls-medium", "german_speaker": 7}]}
        )
        self.assertEqual(s.voices[0].german.speaker, 7)
        self.assertEqual(s.voices[0].voice_for("de").name, "de_DE-mls-medium")


if __name__ == "__main__":
    unittest.main(verbosity=2)
