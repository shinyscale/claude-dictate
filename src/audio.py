"""
Audio recording module for Claude Dictate
Handles audio recording with push-to-talk functionality.

Windows (and the f235 dev/test checkout) record through pyaudio
(PortAudio). The Mac has no ready pyaudio wheel and no brew/compiler to
build one, so it records through sounddevice instead -- same PortAudio
underneath, bundled in the wheel, no build tools needed. Both paths feed
the rest of the pipeline the same raw 16-bit PCM bytes.
"""

import struct
import sys
import wave
import tempfile
import threading
from array import array
from typing import Optional, Callable, List

from .devices import match_device

_IS_DARWIN = sys.platform == "darwin"

if _IS_DARWIN:
    import sounddevice
    pyaudio = None
else:
    import pyaudio
    sounddevice = None


class AudioRecorder:
    """Handles audio recording with push-to-talk functionality."""

    def __init__(
        self,
        sample_rate: int = 16000,
        channels: int = 1,
        chunk_size: int = 1024,
        device_index: Optional[int] = None,
        on_level_update: Optional[Callable[[float], None]] = None,
        device_name: Optional[str] = None,
    ):
        """
        Initialize the audio recorder.

        Args:
            sample_rate: Audio sample rate in Hz (default 16000 for Whisper)
            channels: Number of audio channels (1 for mono)
            chunk_size: Size of audio chunks to read
            device_index: Index of input device (None for default)
            on_level_update: Callback for audio level updates (0.0-1.0)
            device_name: Name of the input device. Wins over device_index:
                it is looked up fresh for every recording, because Windows
                renumbers indexes when devices or drivers change.
        """
        self.sample_rate = sample_rate
        self.channels = channels
        self.chunk_size = chunk_size
        self.device_index = device_index
        self.device_name = device_name
        self.on_level_update = on_level_update
        self._warned_missing = False
        # Facts about the last finished recording, so "nothing was heard"
        # can say whether the hold was too short or the microphone silent.
        self.last_seconds = 0.0
        self.last_peak = 0.0

        self.audio = None  # pyaudio.PyAudio instance; unused on the Mac
        self.stream = None
        self.frames: List[bytes] = []
        self.is_recording = False
        self.record_thread: Optional[threading.Thread] = None

    @staticmethod
    def get_input_devices() -> List[dict]:
        """
        Get list of available audio input devices.

        Returns:
            List of dicts with 'index', 'name', and 'channels' for each device.
        """
        if _IS_DARWIN:
            devices = []
            for i, info in enumerate(sounddevice.query_devices()):
                if info.get("max_input_channels", 0) > 0:
                    devices.append({
                        "index": i,
                        "name": info.get("name", f"Device {i}"),
                        "channels": info.get("max_input_channels", 1),
                    })
            return devices

        devices = []
        audio = pyaudio.PyAudio()
        try:
            for i in range(audio.get_device_count()):
                try:
                    info = audio.get_device_info_by_index(i)
                    if info.get('maxInputChannels', 0) > 0:
                        devices.append({
                            'index': i,
                            'name': info.get('name', f'Device {i}'),
                            'channels': info.get('maxInputChannels', 1)
                        })
                except Exception:
                    continue
        finally:
            audio.terminate()
        return devices

    def set_device(self, device_index: Optional[int],
                   device_name: Optional[str] = None) -> None:
        """Set the input device (name preferred, index as fallback)."""
        self.device_index = device_index
        self.device_name = device_name
        self._warned_missing = False

    def _resolve_device(self) -> Optional[int]:
        """Index to open for this recording. A saved name is looked up now;
        if that microphone is gone, fall back to the system default rather
        than to a stale index that may be a different input."""
        if not self.device_name:
            return self.device_index
        found = match_device(self.get_input_devices(), self.device_name)
        if found is None and not self._warned_missing:
            self._warned_missing = True
            print(f"[Audio] Microphone {self.device_name!r} not found; "
                  f"using the system default input")
        return found

    def start_recording(self) -> None:
        """Start recording audio."""
        if self.is_recording:
            return

        device_index = self._resolve_device()
        self.frames = []
        self.is_recording = True

        try:
            if _IS_DARWIN:
                self._start_recording_sounddevice(device_index)
            else:
                self._start_recording_pyaudio(device_index)
        except Exception:
            # Leave no half-open state behind: the next hotkey press must be
            # able to try again.
            self.is_recording = False
            raise

    def _start_recording_pyaudio(self, device_index: Optional[int]) -> None:
        # Create fresh PyAudio instance for each recording session
        if self.audio is None:
            self.audio = pyaudio.PyAudio()

        self.stream = self.audio.open(
            format=pyaudio.paInt16,
            channels=self.channels,
            rate=self.sample_rate,
            input=True,
            input_device_index=device_index,
            frames_per_buffer=self.chunk_size
        )

        self.record_thread = threading.Thread(target=self._record_loop_pyaudio, daemon=True)
        self.record_thread.start()

    def _record_loop_pyaudio(self) -> None:
        """Recording loop that runs in a separate thread."""
        while self.is_recording and self.stream:
            try:
                data = self.stream.read(self.chunk_size, exception_on_overflow=False)
                self.frames.append(data)
                if self.on_level_update:
                    self.on_level_update(self._calculate_level(data))
            except Exception as e:
                print(f"Recording error: {e}")
                break

    def _start_recording_sounddevice(self, device_index: Optional[int]) -> None:
        # sounddevice drives this from PortAudio's own callback thread, so
        # there is no record loop to start here (unlike the pyaudio path).
        def callback(indata, _frames, _time_info, _status) -> None:
            data = bytes(indata)
            self.frames.append(data)
            if self.on_level_update:
                self.on_level_update(self._calculate_level(data))

        self.stream = sounddevice.RawInputStream(
            samplerate=self.sample_rate,
            channels=self.channels,
            dtype="int16",
            blocksize=self.chunk_size,
            device=device_index,
            callback=callback,
        )
        self.stream.start()

    def _calculate_level(self, data: bytes) -> float:
        """Calculate audio level from raw data (0.0-1.0)."""
        count = len(data) // 2
        if count == 0:
            return 0.0
        shorts = struct.unpack(f"{count}h", data)

        # Calculate RMS
        sum_squares = sum(s * s for s in shorts)
        rms = (sum_squares / count) ** 0.5

        # Normalize to 0.0-1.0 (max 16-bit value is 32768)
        # Use 15x amplification for better visualization of typical speech levels
        return min(1.0, rms / 32768.0 * 15)

    def stop_recording(self) -> Optional[str]:
        """
        Stop recording and return path to WAV file.

        Returns:
            Path to the temporary WAV file, or None if no audio was recorded.
        """
        if not self.is_recording:
            return None

        self.is_recording = False

        if _IS_DARWIN:
            if self.stream:
                try:
                    self.stream.stop()
                    self.stream.close()
                except Exception:
                    pass
                self.stream = None
        else:
            if self.record_thread:
                self.record_thread.join(timeout=1.0)
            if self.stream:
                self.stream.stop_stream()
                self.stream.close()
                self.stream = None

        raw = b''.join(self.frames)
        self.last_seconds = len(raw) / 2 / max(1, self.channels) / self.sample_rate
        try:
            samples = array('h', raw[:len(raw) - len(raw) % 2])
            self.last_peak = (max(max(samples), -min(samples)) / 32768.0
                              if samples else 0.0)
        except Exception:
            self.last_peak = 0.0

        if not self.frames:
            # No audio captured, still clean up PyAudio
            if self.audio:
                self.audio.terminate()
                self.audio = None
            return None

        # Get sample width before terminating PyAudio (always 2 bytes for
        # int16 on the sounddevice path, since self.audio stays None there)
        sample_width = self.audio.get_sample_size(pyaudio.paInt16) if self.audio else 2

        # Save to temporary WAV file
        temp_file = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        with wave.open(temp_file.name, 'wb') as wf:
            wf.setnchannels(self.channels)
            wf.setsampwidth(sample_width)
            wf.setframerate(self.sample_rate)
            wf.writeframes(raw)

        # Terminate PyAudio so next recording gets fresh instance
        if self.audio:
            self.audio.terminate()
            self.audio = None

        return temp_file.name

    def cleanup(self) -> None:
        """Clean up audio resources."""
        self.is_recording = False
        if _IS_DARWIN:
            if self.stream:
                try:
                    self.stream.stop()
                    self.stream.close()
                except Exception:
                    pass
                self.stream = None
        else:
            if self.stream:
                self.stream.stop_stream()
                self.stream.close()
                self.stream = None
        if self.audio:
            self.audio.terminate()
            self.audio = None

    def __del__(self):
        """Destructor to ensure resources are cleaned up."""
        self.cleanup()
