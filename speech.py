"""Push-to-talk recording and speech playback. No remote requests in this module."""
from functools import lru_cache
from io import BytesIO
from pathlib import Path
import ctypes
import os
import re
import subprocess
import tempfile
import threading
import wave

from locations import BUNDLE, LINUX, MAC, WINDOWS, child_options

SAMPLE_RATE = 16000
MAX_SECONDS = 120


def recording(pcm):
    if len(pcm) < SAMPLE_RATE // 2 or len(pcm) > MAX_SECONDS * SAMPLE_RATE * 2:
        raise ValueError("Record between a quarter of a second and two minutes.")
    stream = BytesIO()
    with wave.open(stream, "wb") as output:
        output.setnchannels(1)
        output.setsampwidth(2)
        output.setframerate(SAMPLE_RATE)
        output.writeframes(pcm)
    return stream.getvalue()


class Recorder:
    def __init__(self):
        self.device = None
        self.audio = bytearray()

    def capture(self):
        while True:
            chunk = bytes((yield))
            room = MAX_SECONDS * SAMPLE_RATE * 2 - len(self.audio)
            if room > 0:
                self.audio.extend(chunk[:room])

    def start(self):
        if self.device:
            raise ValueError("A recording is already in progress.")
        self.audio.clear()
        try:
            import miniaudio
            self.device = miniaudio.CaptureDevice(nchannels=1, sample_rate=SAMPLE_RATE,
                                                   buffersize_msec=65, app_name="Custom Codex")
            if "null" in str(self.device.backend).lower():
                raise ValueError
            stream = self.capture()
            next(stream)
            self.device.start(stream)
        except Exception:
            self.close()
            raise ValueError("Microphone unavailable. Allow microphone access in your system settings, "
                             "choose a default input device or import a recording.") from None

    def close(self):
        device, self.device = self.device, None
        if device:
            try:
                device.close()
            except Exception:
                pass

    def finish(self):
        self.close()
        try:
            return recording(self.audio)
        finally:
            self.audio.clear()


def for_speech(text):
    text = re.sub(r"\x60{3}.*?(?:\x60{3}|$)", " Code omitted. ", text, flags=re.S)
    text = re.sub(r"\[([^\]]+)\]\(https?://\S+?\)", r"\1", text)
    text = re.sub(r"https?://\S+", "link", text)
    return " ".join(re.sub(r"[#*\x60\x00]", "", text).split())[:8000]


_synth_lock = threading.Lock()


@lru_cache(maxsize=1)
def _load_voice(folder):
    def library(suffix):
        name = "libflite" + suffix + ".so.1"
        return ctypes.CDLL(str(Path(folder) / name) if folder else name, mode=ctypes.RTLD_GLOBAL)
    base = library("")
    base.flite_init.argtypes = []
    base.flite_init.restype = ctypes.c_int
    base.flite_init()
    english, lex, slt = library("_usenglish"), library("_cmulex"), library("_cmu_us_slt")
    slt.register_cmu_us_slt.argtypes = [ctypes.c_char_p]
    slt.register_cmu_us_slt.restype = ctypes.c_void_p
    voice = slt.register_cmu_us_slt(None)
    if not voice:
        raise ValueError("The local speech voice is unavailable.")
    base.flite_text_to_speech.argtypes = [ctypes.c_char_p, ctypes.c_void_p, ctypes.c_char_p]
    base.flite_text_to_speech.restype = ctypes.c_float
    return base, voice, english, lex, slt


def synthesize(text):
    """Render Linux speech in short chunks. Keep recorded and generated speech out of app history."""
    folder = str(BUNDLE / "speech") if BUNDLE else ""
    with _synth_lock, tempfile.TemporaryDirectory(prefix="custom-codex-voice-") as temp:
        base, voice, *_ = _load_voice(folder)
        path = Path(temp) / "speech.wav"
        base.flite_text_to_speech(text.encode("utf8"), voice, os.fsencode(path))
        if not path.is_file():
            raise ValueError("The local voice could not read this text.")
        return path.read_bytes()


def play(data, stop):
    import miniaudio
    decoded = miniaudio.decode(data, nchannels=1, sample_rate=SAMPLE_RATE)
    stream = miniaudio.stream_raw_pcm_memory(decoded.samples, 1, 2)
    with miniaudio.PlaybackDevice(nchannels=1, sample_rate=SAMPLE_RATE, buffersize_msec=80,
                                   app_name="Custom Codex") as device:
        if "null" in str(device.backend).lower():
            raise ValueError("Choose a working audio output device.")
        if not stop.is_set():
            device.start(stream)
            stop.wait(len(decoded.samples) / SAMPLE_RATE + .2)


def _system_voice(text, stop):
    if MAC:
        cmd = ["/usr/bin/say"]
    elif WINDOWS:
        # Only the fixed script appears on the command line. Text goes through stdin as data.
        shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
        cmd = [str(shell), "-NoProfile", "-NonInteractive", "-Command",
               "$ErrorActionPreference='Stop'; [Console]::InputEncoding=[Text.Encoding]::UTF8; "
               "Add-Type -AssemblyName System.Speech; "
               "$voice=New-Object System.Speech.Synthesis.SpeechSynthesizer; "
               "$voice.Speak([Console]::In.ReadToEnd()); $voice.Dispose()"]
    else:
        raise ValueError("No supported system speech engine.")
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, **child_options()) as proc:
        try:
            data = text.encode("utf8")
            while not stop.is_set():
                try:
                    proc.communicate(input=data, timeout=.2)
                    if proc.returncode:
                        raise ValueError("Check your speech voice and audio output settings.")
                    return
                except subprocess.TimeoutExpired:
                    data = None
        finally:
            if proc.poll() is None:
                proc.terminate()


def speak(text, stop):
    text = for_speech(text)
    if not text:
        raise ValueError("There is no reply text to read.")
    if not LINUX:
        _system_voice(text, stop)
        return
    while text and not stop.is_set():
        end = len(text)
        if end > 450:
            end = max(text.rfind(". ", 120, 450), text.rfind("? ", 120, 450)) + 1
            if end < 2:
                end = text.rfind(" ", 120, 450)
            if end < 1:
                end = 450
        data = synthesize(text[:end])
        text = text[end:].lstrip()
        if not stop.is_set():
            play(data, stop)
