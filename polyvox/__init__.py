"""Public file and live-PCM transcription interfaces."""

from .config import Settings
from .engine import ChannelEngine, Engine
from .output import format_srt, format_vtt
from .service import TranscriptionService as Transcriber

__version__ = "1.1.0"
__all__ = [
    "ChannelEngine",
    "Engine",
    "Settings",
    "Transcriber",
    "__version__",
    "format_srt",
    "format_vtt",
]
