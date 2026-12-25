"""Local speech-to-text (D117): faster-whisper on CPU, loaded once."""

import asyncio
import io
import itertools
from collections.abc import Callable
from dataclasses import dataclass

import av
import numpy as np
from faster_whisper import WhisperModel

from ..errors import AudioTooLongError, GatewayError, InvalidAudioError
from ..registry import SttRole

SAMPLE_RATE = 16000  # Whisper's input rate


@dataclass(frozen=True)
class Transcript:
    text: str
    duration_s: float


class Transcriber:
    def __init__(
        self, role: SttRole, loader: Callable[..., WhisperModel] = WhisperModel
    ) -> None:
        self._role = role
        self._loader = loader
        self._model: WhisperModel | None = None
        # One transcription at a time: parallel runs only fight over the same cores.
        self._lock = asyncio.Lock()

    @property
    def loaded(self) -> bool:
        return self._model is not None

    async def load(self) -> None:
        if self._model is None:
            self._model = await asyncio.to_thread(
                self._loader,
                self._role.model,
                device="cpu",
                compute_type=self._role.compute_type,
            )

    async def transcribe(self, audio: bytes) -> Transcript:
        if self._model is None:
            raise GatewayError("stt model is not loaded")
        async with self._lock:
            return await asyncio.to_thread(self._transcribe, self._model, audio)

    def _transcribe(self, model: WhisperModel, audio: bytes) -> Transcript:
        samples = decode(audio, self._role.max_audio_s)
        segments, _ = model.transcribe(
            samples, beam_size=self._role.beam_size, vad_filter=self._role.vad_filter
        )
        # Segments are lazy: the model runs while they are read.
        text = " ".join(s.text.strip() for s in segments)
        return Transcript(text.strip(), round(samples.size / SAMPLE_RATE, 2))


def decode(audio: bytes, max_s: float) -> np.ndarray:
    """Decode any format ffmpeg reads to 16 kHz mono float32.

    Stops as soon as the audio passes `max_s`, so a small, highly compressed file
    can't expand into gigabytes of samples.
    """
    max_samples = int(max_s * SAMPLE_RATE)
    resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
    chunks, total = [], 0
    try:
        with av.open(io.BytesIO(audio)) as container:
            # The trailing None flushes the resampler.
            for frame in itertools.chain(container.decode(audio=0), [None]):
                for out in resampler.resample(frame):
                    chunk = out.to_ndarray().reshape(-1)
                    total += chunk.size
                    if total > max_samples:
                        raise AudioTooLongError(f"audio is longer than {max_s:g} s")
                    chunks.append(chunk)
    except (av.FFmpegError, IndexError, ValueError) as e:
        raise InvalidAudioError("audio could not be decoded") from e
    if not chunks:
        raise InvalidAudioError("audio has no samples")
    return np.concatenate(chunks).astype(np.float32) / 32768.0
