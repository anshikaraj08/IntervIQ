import io
import wave
from types import SimpleNamespace

import numpy as np
import pytest

from gateway.adapters.stt import SAMPLE_RATE, Transcriber, decode
from gateway.adapters.tts import Speaker
from gateway.errors import AudioTooLongError, GatewayError, InvalidAudioError
from gateway.registry import SttRole, TtsRole

pytestmark = pytest.mark.anyio

STT = SttRole(
    provider="faster-whisper",
    model="tiny",
    compute_type="int8",
    beam_size=1,
    vad_filter=False,
    max_audio_bytes=1000,
    max_audio_s=2,
)


def wav_bytes(seconds, rate=8000):
    """A 440 Hz tone, so the decoder must also resample to 16 kHz."""
    t = np.arange(int(seconds * rate)) / rate
    samples = (np.sin(2 * np.pi * 440 * t) * 10000).astype(np.int16)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(samples.tobytes())
    return buffer.getvalue()


def test_decode_resamples_to_16k_mono_float():
    samples = decode(wav_bytes(1.5), max_s=2)
    assert samples.dtype == np.float32
    assert abs(samples.size - 1.5 * SAMPLE_RATE) < 100
    assert 0.2 < np.abs(samples).max() <= 1


def test_decode_rejects_long_and_broken_audio():
    with pytest.raises(AudioTooLongError):
        decode(wav_bytes(3), max_s=2)
    with pytest.raises(InvalidAudioError):
        decode(b"not audio at all", max_s=2)


class FakeWhisper:
    def transcribe(self, samples, **kwargs):
        self.kwargs = kwargs
        segments = [SimpleNamespace(text=" Hello"), SimpleNamespace(text=" world. ")]
        return iter(segments), None


async def test_transcriber_joins_segments_with_role_params():
    model = FakeWhisper()
    transcriber = Transcriber(STT, loader=lambda *a, **k: model)
    with pytest.raises(GatewayError, match="not loaded"):
        await transcriber.transcribe(wav_bytes(1))
    await transcriber.load()
    transcript = await transcriber.transcribe(wav_bytes(1))
    assert transcript.text == "Hello world."
    assert transcript.duration_s == pytest.approx(1, abs=0.01)
    assert model.kwargs == {"beam_size": 1, "vad_filter": False}


class FakeVoice:
    def synthesize_wav(self, text, wav):
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(22050)
        wav.writeframes(b"\x00\x00" * len(text))


def tts_role(voices_dir):
    return TtsRole(
        provider="piper",
        voice="en_US-lessac-medium",
        voices_dir=voices_dir,
        max_chars=10,
    )


async def test_speaker_needs_the_downloaded_voice(tmp_path):
    with pytest.raises(RuntimeError, match="piper_tts.download_voices"):
        await Speaker(tts_role(tmp_path), loader=lambda p: FakeVoice()).load()


async def test_speaker_returns_a_wav_file(tmp_path):
    (tmp_path / "en_US-lessac-medium.onnx").touch()
    loaded = []
    speaker = Speaker(
        tts_role(tmp_path), loader=lambda p: loaded.append(p) or FakeVoice()
    )
    await speaker.load()
    assert loaded == [tmp_path / "en_US-lessac-medium.onnx"]
    audio = await speaker.speak("Hi there")
    with wave.open(io.BytesIO(audio)) as w:
        assert (w.getframerate(), w.getnframes()) == (22050, 8)
