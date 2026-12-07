"""End-to-end check: start polyglot_tts.py as a process (as the app does),
with a mock Piper, and talk to it over TCP like Home Assistant would."""

import array
import asyncio
import json
import socket
import sys
import tempfile
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "polyglot_tts"
sys.path.insert(0, str(APP))
import polyglot_tts as pt  # noqa: E402


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def mock_piper(reader, writer):
    event = await pt.read_event(reader)
    if event and event.type == "synthesize":
        text = event.data["text"]
        fmt = {"rate": 22050, "width": 2, "channels": 1}
        pcm = array.array("h", [500] * (220 * len(text))).tobytes()
        await pt.write_event(writer, pt.Event("audio-start", dict(fmt)))
        await pt.write_event(writer, pt.Event("audio-chunk", dict(fmt), pcm))
        await pt.write_event(writer, pt.Event("audio-stop", {}))
    writer.close()


async def main():
    piper = await asyncio.start_server(mock_piper, "127.0.0.1", 0)
    piper_port = piper.sockets[0].getsockname()[1]
    router_port = free_port()
    opts = json.loads(json.dumps({
        "piper_host": "127.0.0.1", "piper_port": piper_port, "port": router_port,
        "gap_ms": 120, "debug_logging": False,
        "voices": [
            {"name": "aki", "description": "Aki", "english_voice": "en_US-amy-medium",
             "japanese_voice": "ja_JP-hi_fi_captain-medium"},
            {"name": "lukas", "description": "Lukas", "english_voice": "en_US-ryan-medium",
             "german_voice": "de_DE-thorsten-high"},
        ],
    }))
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
        json.dump(opts, f)
    proc = await asyncio.create_subprocess_exec(
        sys.executable, str(APP / "polyglot_tts.py"), "--options", f.name,
        stderr=asyncio.subprocess.PIPE,
    )
    log = []
    while True:
        line = (await asyncio.wait_for(proc.stderr.readline(), 10)).decode()
        log.append(line)
        if "Ready" in line:
            break

    reader, writer = await asyncio.open_connection("127.0.0.1", router_port)
    await pt.write_event(writer, pt.Event("describe"))
    info = await pt.read_event(reader)
    print("info voices:", [(v["name"], v["languages"]) for v in info.data["tts"][0]["voices"]])

    await pt.write_event(writer, pt.Event("synthesize-start", {"voice": {"name": "aki"}}))
    text = "Good morning is おはようございます。That means: good morning. 毎朝、会いますか。"
    for i in range(0, len(text), 4):
        await pt.write_event(writer, pt.Event("synthesize-chunk", {"text": text[i:i + 4]}))
    await pt.write_event(writer, pt.Event("synthesize-stop"))
    types = []
    while True:
        event = await asyncio.wait_for(pt.read_event(reader), 10)
        types.append(event.type)
        if event.type == "synthesize-stopped":
            break
    print("events:", {t: types.count(t) for t in dict.fromkeys(types)})

    # German: one marked reply and one where the agent forgot the marks.
    for text in ("«Guten Morgen!» That means good morning.",
                 "In German, you say Ich liebe dich. It means I love you."):
        await pt.write_event(writer, pt.Event("synthesize", {"text": text, "voice": {"name": "lukas"}}))
        types = []
        while True:
            event = await asyncio.wait_for(pt.read_event(reader), 10)
            types.append(event.type)
            if event.type == "audio-stop":
                break
        print("german events:", {t: types.count(t) for t in dict.fromkeys(types)})
    writer.close()

    proc.terminate()  # SIGTERM, as Supervisor sends when it stops the app
    rest = (await proc.stderr.read()).decode()
    print("exit code:", await proc.wait())
    print("router log:")
    print("".join(log) + rest)
    piper.close()


asyncio.run(main())
