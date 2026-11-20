"""Registrazione audio locale per lo STT."""

from __future__ import annotations

import audioop
import logging
import shutil
import subprocess
import tempfile
import threading
import time
import wave
from collections import deque
from pathlib import Path
from typing import Any, Dict, Optional

from ..core.errors import VoiceError

_log = logging.getLogger("amy.voice")

_SOUNDDEVICE: Optional[Any] = None

#: Attesa massima oltre la durata richiesta per aprire e leggere il flusso.
#: PortAudio può bloccarsi dentro il HAL di CoreAudio: senza un limite il
#: backend resterebbe appeso per sempre (osservato il 2026-11-01).
_GRACE_SECONDS = 6.0

#: Dopo un blocco non si ritenta subito: il dispositivo è in uno stato
#: rotto e ogni tentativo lascerebbe un altro thread fermo nel HAL.
_STUCK_COOLDOWN_SECONDS = 60.0


class Recorder:
    def __init__(self, engine: str = "ffmpeg", device: str = ":0") -> None:
        self.engine = engine
        self.device = device

    def status(self) -> Dict[str, Any]:
        if self.engine == "sox":
            path = shutil.which("sox")
        else:
            path = shutil.which("ffmpeg")
        return {
            "available": bool(path),
            "engine": self.engine,
            "path": path,
            "device": self.device,
            "nota": "La prima registrazione richiede il permesso Microfono in Impostazioni di Sistema.",
        }

    def record(self, seconds: float = 5.0, *, path: Path = None) -> Path:
        seconds = max(1.0, min(float(seconds), 30.0))
        if path is None:
            handle = tempfile.NamedTemporaryFile(prefix="amy-audio-", suffix=".wav", delete=False)
            handle.close()
            path = Path(handle.name)
        if self.engine == "sox":
            if not shutil.which("sox"):
                raise VoiceError("sox non è installato: impossibile registrare.", detail="Installa sox oppure usa ffmpeg.")
            command = ["sox", "-d", "-c", "1", "-r", "16000", str(path), "trim", "0", str(seconds)]
        else:
            if not shutil.which("ffmpeg"):
                raise VoiceError(
                    "ffmpeg non è installato: impossibile registrare dal microfono.",
                    detail="Installa ffmpeg (per esempio con Homebrew) e concedi il permesso Microfono.",
                )
            command = [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "avfoundation",
                "-i",
                self.device,
                "-t",
                str(seconds),
                "-ac",
                "1",
                "-ar",
                "16000",
                "-y",
                str(path),
            ]
        try:
            process = subprocess.run(command, capture_output=True, text=True, timeout=seconds + 20)
        except subprocess.TimeoutExpired as exc:
            raise VoiceError("La registrazione non è terminata in tempo.") from exc
        if process.returncode != 0:
            raise VoiceError(
                "Registrazione non riuscita. Verifica microfono e permessi.",
                detail=process.stderr[-500:],
            )
        if not path.exists() or path.stat().st_size == 0:
            raise VoiceError("La registrazione è vuota.")
        return path


class SoundDeviceRecorder:
    """Registrazione dal microfono con ``sounddevice`` (PortAudio), se installato.

    Scrive un WAV PCM 16 bit mono a 16 kHz con il modulo standard ``wave``:
    nessun file temporaneo intermedio e nessun processo esterno.

    L'apertura del flusso può bloccarsi dentro il HAL di CoreAudio senza
    restituire il controllo (osservato su macOS con due flussi rimasti aperti
    e il permesso Microfono da riconcedere). Per questo la cattura avviene in
    un thread separato con un limite di tempo: oltre il limite la chiamata
    fallisce con un ``VoiceError`` onesto e il registratore resta marcato come
    non rispondente, invece di bloccare backend e dashboard all'infinito.
    """

    def __init__(self, device: str = "", samplerate: int = 16000, timeout: Optional[float] = None) -> None:
        self.device = device
        self.samplerate = int(samplerate)
        self.timeout = float(timeout) if timeout and float(timeout) > 0 else None
        self._stuck_until = 0.0
        self._last_error = ""
        self._busy = threading.Lock()
        # Il nome del dispositivo viene letto una sola volta: interrogare
        # PortAudio a ogni /api/state può bloccarsi mentre il microfono è
        # aperto e faceva fallire il controllo di salute del backend.
        self._device_label = ""
        module = self.module()
        if module is not None:
            try:
                device_arg = self._device_arg()
                info = (
                    module.query_devices(device_arg)
                    if device_arg is not None
                    else module.query_devices(kind="input")
                )
                self._device_label = str(info.get("name", "") or "")
            except Exception:  # pragma: no cover - dipende dal HAL
                self._device_label = ""

    @staticmethod
    def module():
        """Restituisce il modulo ``sounddevice`` oppure None se non installato."""
        global _SOUNDDEVICE
        if _SOUNDDEVICE is False:
            return None
        if _SOUNDDEVICE is None:
            try:
                import sounddevice  # type: ignore
            except Exception:  # pragma: no cover - dipende dall'ambiente
                _SOUNDDEVICE = False
                return None
            _SOUNDDEVICE = sounddevice
        return _SOUNDDEVICE

    def _device_arg(self):
        value = str(self.device or "").strip()
        if not value:
            return None
        if value.isdigit():
            return int(value)
        module = self.module()
        if module is None:
            return None
        wanted = value.lower()
        try:
            for index, info in enumerate(module.query_devices()):
                if int(info.get("max_input_channels", 0) or 0) <= 0:
                    continue
                name = str(info.get("name", "") or "")
                if wanted == name.lower() or wanted in name.lower():
                    return index
        except Exception:  # pragma: no cover - dipende dal HAL
            return None
        return None

    def status(self) -> Dict[str, Any]:
        module = self.module()
        available = module is not None
        name = self._device_label
        stuck = self.is_stuck()
        if available and stuck:
            nota = (
                "Il microfono non ha risposto. Riavvia il servizio audio di macOS "
                "(o il Mac) e riprova; nel frattempo Amy non registra."
            )
        else:
            nota = "La prima registrazione richiede il permesso Microfono in Impostazioni di Sistema."
        return {
            "available": available,
            "engine": "sounddevice",
            "path": "sounddevice" if module is not None else None,
            "device": name or (str(self.device) if self.device else "predefinito"),
            "samplerate": self.samplerate,
            "stuck": stuck,
            "problem": self._last_error,
            "nota": nota,
        }

    def is_stuck(self) -> bool:
        """Vero se l'ultima cattura è rimasta bloccata nel HAL audio."""
        return time.monotonic() < self._stuck_until

    def reset(self) -> None:
        """Dimentica un blocco precedente: serve solo dopo un intervento umano."""
        self._stuck_until = 0.0
        self._last_error = ""

    def _mark_stuck(self, detail: str) -> None:
        self._stuck_until = time.monotonic() + _STUCK_COOLDOWN_SECONDS
        self._last_error = detail
        _log.warning(
            "Microfono non rispondente (%s): sospendo le registrazioni per %.0f s",
            detail,
            _STUCK_COOLDOWN_SECONDS,
        )

    def _capture(self, module: Any, seconds: float) -> bytes:
        frames = bytearray()
        with module.RawInputStream(
            samplerate=self.samplerate,
            channels=1,
            dtype="int16",
            device=self._device_arg(),
        ) as stream:
            remaining = int(seconds * self.samplerate)
            while remaining > 0:
                chunk, _overflowed = stream.read(min(4096, remaining))
                data = bytes(chunk)
                frames.extend(data)
                remaining -= len(data) // 2
        return bytes(frames)

    def _capture_until_silence(
        self,
        module: Any,
        max_seconds: float,
        silence_s: float,
        start_timeout_s: float,
    ) -> bytes:
        """Cattura fino a ``silence_s`` secondi di silenzio dopo il parlato.

        Il rumore di fondo viene stimato sui frame senza voce: la soglia si
        adatta al microfono invece di usare un valore fisso. Il limite massimo
        evita registrazioni infinite se l'ambiente è rumoroso.
        """
        frame_ms = 30
        frame_samples = int(self.samplerate * frame_ms / 1000)
        silence_frames = max(1, int(silence_s * 1000 / frame_ms))
        pre = deque(maxlen=10)  # 300 ms di pre-roll
        frames = bytearray()
        noise = 0.010
        speech_run = 0
        silence_run = 0
        speaking = False
        started = time.monotonic()
        max_frames = int(max_seconds * 1000 / frame_ms)
        with module.RawInputStream(
            samplerate=self.samplerate,
            channels=1,
            dtype="int16",
            device=self._device_arg(),
        ) as stream:
            captured = 0
            while captured < max_frames:
                chunk, _overflowed = stream.read(frame_samples)
                data = bytes(chunk)
                if not data:
                    break
                rms = audioop.rms(data, 2) / 32768.0
                threshold = max(0.010, noise * 1.2)
                if not speaking:
                    pre.append(data)
                    if rms > threshold:
                        speech_run += 1
                    else:
                        speech_run = 0
                        noise = noise * 0.9 + rms * 0.1
                    if speech_run >= 3:
                        speaking = True
                        frames.extend(b"".join(pre))
                        pre.clear()
                        silence_run = 0
                    elif time.monotonic() - started > start_timeout_s:
                        break
                else:
                    frames.extend(data)
                    captured += 1
                    silence_run = silence_run + 1 if rms <= threshold else 0
                    if silence_run >= silence_frames:
                        break
        return bytes(frames)

    def record_until_silence(
        self,
        max_seconds: float = 15.0,
        *,
        silence_s: float = 1.0,
        start_timeout_s: float = 6.0,
        path: Path = None,
    ) -> Path:
        """Registra un turno vocale e si ferma dopo una pausa.

        A differenza di ``record`` non impone una durata fissa: un indirizzo
        email o una frase lunga non vengono tagliati, mentre una risposta breve
        non fa attendere il massimo.
        """
        module = self.module()
        if module is None:
            raise VoiceError(
                "sounddevice non è installato: impossibile registrare.",
                detail="Installa sounddevice con pip3 install --user sounddevice.",
            )
        if self.is_stuck():
            raise VoiceError(
                "Il microfono non risponde: nessuna registrazione è stata avviata.",
                detail=self._last_error,
            )
        if not self._busy.acquire(blocking=False):
            raise VoiceError("Una registrazione è già in corso.")
        try:
            max_seconds = max(2.0, min(float(max_seconds), 30.0))
            silence_s = max(0.4, min(float(silence_s), 3.0))
            start_timeout_s = max(1.0, min(float(start_timeout_s), 15.0))
            if path is None:
                handle = tempfile.NamedTemporaryFile(prefix="amy-audio-", suffix=".wav", delete=False)
                handle.close()
                path = Path(handle.name)
            outcome: Dict[str, Any] = {}
            limit = start_timeout_s + max_seconds + _GRACE_SECONDS

            def capture() -> None:
                try:
                    outcome["frames"] = self._capture_until_silence(
                        module, max_seconds, silence_s, start_timeout_s
                    )
                except BaseException as exc:  # pragma: no cover - dipende dal HAL
                    outcome["error"] = exc

            worker = threading.Thread(target=capture, name="amy-vad", daemon=True)
            worker.start()
            worker.join(limit)
            if worker.is_alive():
                detail = "PortAudio non ha restituito il controllo entro %.1f s." % limit
                self._mark_stuck(detail)
                try:
                    path.unlink()
                except OSError:
                    pass
                raise VoiceError(
                    "Il microfono non risponde: la registrazione è stata interrotta.",
                    detail=detail,
                )
            error = outcome.get("error")
            if isinstance(error, VoiceError):
                raise error
            if error is not None:
                raise VoiceError(
                    "Registrazione non riuscita. Verifica microfono e permessi.",
                    detail=str(error)[:300],
                )
            frames = outcome.get("frames") or b""
            if not frames:
                raise VoiceError("La registrazione è vuota.")
            with wave.open(str(path), "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(self.samplerate)
                wav.writeframes(frames)
            self.reset()
            return path
        finally:
            self._busy.release()

    def record(self, seconds: float = 5.0, *, path: Path = None) -> Path:
        module = self.module()
        if module is None:
            raise VoiceError(
                "sounddevice non è installato: impossibile registrare.",
                detail="Installa sounddevice con pip3 install --user sounddevice.",
            )
        if self.is_stuck():
            raise VoiceError(
                "Il microfono non risponde: nessuna registrazione è stata avviata.",
                detail=self._last_error,
            )
        if not self._busy.acquire(blocking=False):
            raise VoiceError("Una registrazione è già in corso.")
        try:
            seconds = max(1.0, min(float(seconds), 30.0))
            if path is None:
                handle = tempfile.NamedTemporaryFile(prefix="amy-audio-", suffix=".wav", delete=False)
                handle.close()
                path = Path(handle.name)
            limit = self.timeout if self.timeout else seconds + _GRACE_SECONDS
            outcome: Dict[str, Any] = {}

            def capture() -> None:
                try:
                    outcome["frames"] = self._capture(module, seconds)
                except BaseException as exc:  # pragma: no cover - dipende dal HAL
                    outcome["error"] = exc

            worker = threading.Thread(target=capture, name="amy-record", daemon=True)
            worker.start()
            worker.join(limit)
            if worker.is_alive():
                detail = (
                    "PortAudio non ha restituito il controllo entro %.1f s. "
                    "Chiudi le altre app che usano il microfono e riavvia il Mac "
                    "se il problema resta." % limit
                )
                self._mark_stuck(detail)
                try:
                    path.unlink()
                except OSError:
                    pass
                raise VoiceError(
                    "Il microfono non risponde: la registrazione è stata interrotta.",
                    detail=detail,
                )
            error = outcome.get("error")
            if isinstance(error, VoiceError):
                raise error
            if error is not None:
                raise VoiceError(
                    "Registrazione non riuscita. Verifica microfono e permessi.",
                    detail=str(error)[:300],
                )
            frames = outcome.get("frames") or b""
            if not frames:
                raise VoiceError("La registrazione è vuota.")
            with wave.open(str(path), "wb") as wav:
                wav.setnchannels(1)
                wav.setsampwidth(2)
                wav.setframerate(self.samplerate)
                wav.writeframes(frames)
            self.reset()
            return path
        finally:
            self._busy.release()


def build_recorder(config) -> Any:
    """Sceglie il registratore migliore disponibile.

    ``auto`` preferisce ``sounddevice`` (nessun processo esterno), poi ffmpeg e
    sox. Un motore scelto esplicitamente viene rispettato.
    """
    engine = str(config.get("voice.recorder.engine", "auto") or "auto").lower()
    device = str(config.get("voice.recorder.device", "") or "")
    samplerate = int(config.get("voice.recorder.samplerate", 16000) or 16000)
    if engine in {"sounddevice", "portaudio"}:
        return SoundDeviceRecorder(device, samplerate)
    if engine == "auto":
        candidate = SoundDeviceRecorder(device, samplerate)
        if candidate.status().get("available"):
            return candidate
        engine = "ffmpeg"
    return Recorder(engine, device or ":0")
