"""Offline Windows speech for the Routes pilot. Audio stays in memory."""
import io
import os
from pathlib import Path
import subprocess
import wave

MAX_SECONDS = 20
MAX_COMMAND = 300
MAX_REPLY = 500
MAX_WAV_BYTES = 16_000 * MAX_SECONDS * 2 + 4096
_HELPER = Path(__file__).with_name('routes_voice.ps1')


class VoiceError(ValueError):
    """A safe, user-facing speech error."""


def _windows_available():
    return os.name == 'nt' and _HELPER.is_file()


def available():
    # Keep the existing UI's spoken-reply gate specific to Windows TTS.
    return _windows_available()


def can_transcribe():
    from routes_whisper import available as whisper_available
    return whisper_available() or _windows_available()


def _run(operation, payload):
    if not _windows_available():
        raise VoiceError('Local Windows speech is not installed. You can still type your request.')
    exe = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32' / 'WindowsPowerShell' / 'v1.0' / 'powershell.exe'
    try:
        job = subprocess.run(
            [str(exe), '-NoProfile', '-NonInteractive', '-File', str(_HELPER), operation],
            input=payload, stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
            timeout=18, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise VoiceError('Windows speech did not respond. Try again or type your request.') from exc
    if job.returncode:
        raise VoiceError('Windows speech could not process that. Try again or type your request.')
    return job.stdout


def transcribe(data, hints=(), *, prefer_whisper=False):
    if not data or len(data) > MAX_WAV_BYTES:
        raise VoiceError('Record a short request, up to 20 seconds.')
    try:
        with wave.open(io.BytesIO(data), 'rb') as recording:
            if (recording.getnchannels(), recording.getsampwidth(), recording.getframerate()) != (1, 2, 16000):
                raise VoiceError('That recording format is not supported. Use the microphone in Routes.')
            frames = recording.getnframes()
            if not 0 < frames <= 16_000 * MAX_SECONDS or len(recording.readframes(frames)) != frames * 2:
                raise VoiceError('Record a short request, up to 20 seconds.')
    except (wave.Error, EOFError) as exc:
        raise VoiceError('I could not read that recording. Try again or type your request.') from exc
    from routes_whisper import available, recognise
    if (hints or prefer_whisper or not _windows_available()) and available():
        try:
            text = ' '.join(recognise(data, hints).split())
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            if not _windows_available():
                raise VoiceError('Local speech could not recognise that. Try again or type your request.') from exc
            text = ' '.join(_run('recognise', data).decode('utf-8', errors='replace').split())
    else:
        text = ' '.join(_run('recognise', data).decode('utf-8', errors='replace').split())
    if not text:
        raise VoiceError('I could not make out the words. Try again or type your request.')
    return text[:MAX_COMMAND]


def speak(text):
    text = ' '.join(text.split())[:MAX_REPLY]
    if not text:
        raise VoiceError('There is no reply to read.')
    pcm = _run('speak', text.encode('utf-8'))
    if len(pcm) < 2 or len(pcm) % 2:
        raise VoiceError('Windows did not produce playable speech.')
    out = io.BytesIO()
    with wave.open(out, 'wb') as audio:
        audio.setparams((1, 2, 16000, 0, 'NONE', 'not compressed'))
        audio.writeframes(pcm)
    return out.getvalue()
