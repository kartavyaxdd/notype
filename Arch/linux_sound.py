import io
import wave

SND_MEMORY = 0

def PlaySound(data, flags=0):
    import sounddevice as sd
    try:
        with wave.open(io.BytesIO(data), "rb") as wav:
            with sd.RawOutputStream(samplerate=wav.getframerate(), channels=wav.getnchannels(), dtype="int16") as stream:
                stream.write(wav.readframes(wav.getnframes()))
    except (OSError, sd.PortAudioError) as exc:
        raise RuntimeError("Audio playback unavailable") from exc
