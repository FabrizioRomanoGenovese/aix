"""Voice from the phone.

Two paths:

* **CLI-native (`mode = "hold"`)**: feed the phone's microphone into a PipeWire virtual
  source and drive the CLI's own hold-to-talk dictation (claude: `/voice`, hold Space).
  While the phone is dictating, the *default* input is switched to the virtual source
  and restored afterwards, so every CLI (SoX / ALSA / cpal / pw-record) records the
  phone without per-process setup, and the laptop's real mic is untouched otherwise.

* **Local transcription (`mode = "whisper"`)**: phone audio → whisper.cpp on the
  laptop → text inserted into the prompt. Always available as the fallback.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import tempfile
from pathlib import Path

log = logging.getLogger("aixd.voice")

SINK = "aix_phone"
RATE = 16000


async def _run(*args: str, input: bytes | None = None, timeout: float = 30) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *args,
        stdin=asyncio.subprocess.PIPE if input is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(input), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        raise
    return proc.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")


class VirtualMic:
    def __init__(self, source_name: str = "aix-mic"):
        self.source = source_name
        self._lock = asyncio.Lock()
        self._prev_default: str | None = None

    @staticmethod
    def available() -> bool:
        return bool(shutil.which("pactl") and shutil.which("pacat"))

    async def ensure(self) -> None:
        _, out, _ = await _run("pactl", "list", "short", "sources")
        if any(line.split("\t")[1:2] == [self.source] for line in out.splitlines()):
            return
        _, sinks, _ = await _run("pactl", "list", "short", "sinks")
        if not any(line.split("\t")[1:2] == [SINK] for line in sinks.splitlines()):
            rc, _, err = await _run(
                "pactl", "load-module", "module-null-sink", f"sink_name={SINK}",
                f"rate={RATE}", "channels=1", "sink_properties=device.description=aix-phone-feed",
            )
            if rc:
                raise RuntimeError(f"could not create {SINK}: {err.strip()}")
        rc, _, err = await _run(
            "pactl", "load-module", "module-remap-source", f"master={SINK}.monitor",
            f"source_name={self.source}", "source_properties=device.description=aix-phone-mic",
        )
        if rc:
            raise RuntimeError(f"could not create {self.source}: {err.strip()}")

    async def begin(self) -> None:
        """Route default input to the phone."""
        await self.ensure()
        _, prev, _ = await _run("pactl", "get-default-source")
        prev = prev.strip()
        if prev and prev != self.source:
            self._prev_default = prev
        await _run("pactl", "set-default-source", self.source)

    async def end(self) -> None:
        if self._prev_default:
            await _run("pactl", "set-default-source", self._prev_default)
            self._prev_default = None

    async def player(self) -> asyncio.subprocess.Process:
        """A pacat process: write s16le mono 16 kHz PCM to its stdin."""
        return await asyncio.create_subprocess_exec(
            "pacat", "--playback", f"--device={SINK}", "--format=s16le", f"--rate={RATE}", "--channels=1",
            "--latency-msec=30", "--client-name=aixd-phone",
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
        )


class Whisper:
    def __init__(self, bin_name: str, model: Path):
        self.bin = bin_name
        self.model = model

    def available(self) -> bool:
        return bool(shutil.which(self.bin) and shutil.which("ffmpeg") and self.model.exists())

    def status(self) -> str:
        if not shutil.which(self.bin):
            return f"{self.bin} not on PATH"
        if not shutil.which("ffmpeg"):
            return "ffmpeg not on PATH"
        if not self.model.exists():
            return f"model missing: {self.model} (run `aix setup-whisper`)"
        return "ok"

    async def transcribe(self, audio: bytes, language: str = "auto") -> str:
        if not self.available():
            raise RuntimeError("whisper unavailable: " + self.status())
        with tempfile.TemporaryDirectory(prefix="aix-stt-") as d:
            wav = os.path.join(d, "in.wav")
            rc, _, err = await _run("ffmpeg", "-loglevel", "error", "-i", "pipe:0", "-ar", str(RATE), "-ac", "1", "-f", "wav", wav, input=audio)
            if rc:
                raise RuntimeError("ffmpeg: " + err.strip()[-300:])
            rc, out, err = await _run(
                self.bin, "-m", str(self.model), "-f", wav, "-nt", "-np", "-l", language, "-t", str(max(2, (os.cpu_count() or 4) - 2)),
                timeout=120,
            )
            if rc:
                raise RuntimeError("whisper: " + err.strip()[-300:])
        return " ".join(line.strip() for line in out.splitlines() if line.strip())
