"""Optional on-device Whisper, preinstalled in the pilot's private folder."""
import io
import os
import site
import wave
import re
import unicodedata
from functools import lru_cache
from pathlib import Path
from threading import Lock, Thread

_engine_lock = Lock()
_warm_lock = Lock()
_warm_started = False
_HOME = Path(os.environ['ROUTES_PRIVATE_RUNTIME']) if os.environ.get('ROUTES_PRIVATE_RUNTIME') else Path(os.environ.get('LOCALAPPDATA', str(Path.home()))) / 'RoutesPilot'
_MODEL = _HOME / 'voice-model-base-en'
_DEPS = _HOME / 'voice-deps'


def available():
    return (_MODEL / 'model.bin').is_file() and (_MODEL / 'tokenizer.json').is_file() and (_DEPS / 'faster_whisper').is_dir()


@lru_cache(maxsize=1)
def _load():
    if not available():
        raise FileNotFoundError('Local voice model is not installed.')
    site.addsitedir(str(_DEPS))
    from faster_whisper import WhisperModel
    return WhisperModel(str(_MODEL), device='cpu', compute_type='int8',
                        cpu_threads=4, num_workers=1, local_files_only=True)


def warm():
    """Load once in the background so the first utterance skips model startup."""
    global _warm_started
    with _warm_lock:
        if _warm_started or not available():
            return
        _warm_started = True

    def load():
        with _engine_lock:
            try:
                _load()
            except (ImportError, OSError, RuntimeError, ValueError):
                # If unavailable, the normal transcription path can handle fallback.
                pass

    Thread(target=load, daemon=True, name='Routes speech warm-up').start()


_COMMON_LOCALITIES = (
    "Gżira", "Ta' Xbiex", "San Ġwann", "Birkirkara", "Ħaż-Żabbar", "Żabbar", "Haz-Zabbar",
    "Ħamrun", "Naxxar", "Mosta", "Sliema", "Marsaxlokk", "Mellieħa",
)
_STREET = re.compile(r"^(?:triq|vjal|pjazza|sqaq|misraħ|telgħa)\b", re.IGNORECASE)
_CONTROL = re.compile(r"^(?:stop|yes|no|cancel|finish|confirm)(?: please)?$", re.IGNORECASE)


def build_hotwords(hints):
    """Provide vocabulary only. Keep full, unique entries and reserve room for street names."""
    groups = [[], [], []]  # Street, standalone place, named outlet
    seen = set()
    for item in (*_COMMON_LOCALITIES, *hints[:288]):
        if not isinstance(item, str):
            continue
        name = " ".join(item.split())
        key = "".join(c for c in unicodedata.normalize("NFKD", name.casefold())
                      if not unicodedata.combining(c))
        if (key in seen or not 3 <= len(name) <= 68 or not any(c.isalpha() for c in name)
                or name.casefold().startswith("dropped pin") or _CONTROL.fullmatch(name)):
            continue
        seen.add(key)
        group = 0 if _STREET.match(name) else (1 if name in _COMMON_LOCALITIES else 2)
        groups[group].append(name)
    words, size = [], 0
    # Round-robin rather than allowing hundreds of first-category names
    # to crowd out uncommon names from every other category.
    for i in range(max(map(len, groups), default=0)):
        for group in groups:
            if i >= len(group):
                continue
            name = group[i]
            cost = len(name) + (2 if words else 0)
            if size + cost <= 480:
                words.append(name)
                size += cost
    return ", ".join(words) or None


def recognise(wav, hints=()):
    # Restrict resource use and keep the speech model resident between requests.
    with _engine_lock:
        model = _load()
        import numpy as np
        with wave.open(io.BytesIO(wav), 'rb') as audio:
            pcm = np.frombuffer(audio.readframes(audio.getnframes()), dtype='<i2').astype('float32') / 32768
        if not pcm.size or float(np.max(np.abs(pcm))) < 0.003:
            return ''
        hotwords = build_hotwords(tuple(hints))
        segments, _ = model.transcribe(
            pcm, language='en', beam_size=3,
            temperature=0, condition_on_previous_text=False,
            hotwords=hotwords, suppress_blank=True,
        )
        return ' '.join(s.text.strip() for s in segments
                        if s.text.strip() and s.no_speech_prob < 0.6)
