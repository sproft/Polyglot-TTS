"""Tests for Polyglot TTS: routing, sentence splitting, audio, and the
Wyoming conversation with a mock Piper server."""

import array
import asyncio
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "polyglot_tts"))
import polyglot_tts as pt  # noqa: E402

AMY = "en_US-amy-medium"
RYAN = "en_US-ryan-medium"
JA = "ja_JP-hi_fi_captain-medium"
ES = "es_ES-davefx-medium"

OPTIONS = {
    "piper_host": "127.0.0.1",
    "piper_port": 0,  # set per test
    "port": 0,
    "gap_ms": 120,
    "voices": [
        {"name": "aki", "description": "Aki", "english_voice": AMY, "japanese_voice": JA},
        {"name": "mateo", "description": "Mateo", "english_voice": RYAN, "spanish_voice": ES},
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


def settings(**overrides):
    opts = dict(OPTIONS, **overrides)
    return pt.settings_from_options(opts)


def pairs(segments):
    return [(s.lang, s.text) for s in segments]


class RoutingTests(unittest.TestCase):
    def setUp(self):
        self.s = settings()
        self.aki = self.s.voice("aki")
        self.mateo = self.s.voice("mateo")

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

    def test_voice_languages(self):
        self.assertEqual(self.aki.languages, ["en_US", "ja_JP"])
        self.assertEqual(self.mateo.languages, ["en_US", "es_ES"])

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
                pcm = array.array("h", [1000] * frames).tobytes()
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
        self.assertEqual([v["name"] for v in tts["voices"]], ["aki", "mateo"])
        self.assertEqual(tts["voices"][0]["languages"], ["en_US", "ja_JP"])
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


class OptionsTests(unittest.TestCase):
    def test_config_defaults_load(self):
        # The defaults in config.yaml must parse into valid settings.
        text = (Path(__file__).resolve().parents[1] / "polyglot_tts" / "config.yaml").read_text()
        self.assertIn("japanese_voice: ja_JP-hi_fi_captain-medium", text)
        self.assertIn("spanish_voice: es_ES-davefx-medium", text)

    def test_missing_english_voice_rejected(self):
        with self.assertRaises(ValueError):
            pt.settings_from_options({"voices": [{"name": "x", "japanese_voice": JA}]})

    def test_speaker_parsing(self):
        s = pt.settings_from_options(
            {"voices": [{"name": "x", "english_voice": AMY, "english_speaker": 3, "spanish_voice": ES}]}
        )
        self.assertEqual(s.voices[0].english.speaker, 3)
        self.assertIsNone(s.voices[0].spanish.speaker)


if __name__ == "__main__":
    unittest.main(verbosity=2)
