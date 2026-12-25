"""Local text-to-speech (D118, D119): a Piper voice on CPU, loaded once."""

import asyncio
import io
import wave
from collections.abc import Callable

from piper_tts import PiperVoice

from ..errors import GatewayError
from ..registry import TtsRole


class Speaker:
    def __init__(
        self, role: TtsRole, loader: Callable[..., PiperVoice] = PiperVoice.load
    ) -> None:
        self._role = role
        self._loader = loader
        self._voice: PiperVoice | None = None
        self._lock = asyncio.Lock()

    @property
    def loaded(self) -> bool:
        return self._voice is not None

    async def load(self) -> None:
        if self._voice is not None:
            return
        path = self._role.voices_dir / f"{self._role.voice}.onnx"
        # Not downloaded here: Piper's downloader has no network timeout.
        if not path.is_file():
            raise RuntimeError(
                f"Piper voice not found at {path}. Download it once, from ai/: "
                "uv run --no-sync python -m piper_tts.download_voices "
                f"{self._role.voice} --data-dir {self._role.voices_dir}"
            )
        self._voice = await asyncio.to_thread(self._loader, path)

    async def speak(self, text: str) -> bytes:
        """Return `text` spoken as a mono 16-bit WAV file."""
        if self._voice is None:
            raise GatewayError("tts voice is not loaded")
        async with self._lock:
            return await asyncio.to_thread(_synthesize, self._voice, text)


def _synthesize(voice: PiperVoice, text: str) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        voice.synthesize_wav(text, wav)
    return buffer.getvalue()
