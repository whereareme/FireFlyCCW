"""Local GPT-SoVITS voice synthesis, portable voice packs, and Live2D lip-sync integration."""

from fireflyccw.voice.bridge import VoiceBridge
from fireflyccw.voice.cloud import CloudTTSClient, CloudTTSError
from fireflyccw.voice.gptsovits import GPTSoVITSClient, GPTSoVITSError, WavAudio, compute_rms_level, parse_wav_pcm
from fireflyccw.voice.launcher import (
    GPTSoVITSProcessManager,
    build_launch_command,
    inspect_gptsovits_dir,
)
from fireflyccw.voice.pack import VOICE_PACK_FILENAME, export_voice_pack, load_voice_pack
from fireflyccw.voice.player import QtAudioPlayer, VoiceAudioCache, VoiceController, infer_voice_mood
from fireflyccw.voice.sanitizer import SentenceStreamSplitter, sanitize_for_tts, split_sentences
from fireflyccw.voice.settings import (
    ALLOWED_API_MODES,
    ALLOWED_CLOUD_FORMATS,
    ALLOWED_DEVICES,
    ALLOWED_FISH_MODELS,
    ALLOWED_LANGS,
    ALLOWED_PROVIDERS,
    ALLOWED_SPLIT_METHODS,
    DEFAULT_TEST_TEXT,
    EMOTION_SLOTS,
    VoiceSettings,
    resolve_emotion_reference,
)

__all__ = [
    "ALLOWED_API_MODES",
    "ALLOWED_CLOUD_FORMATS",
    "ALLOWED_DEVICES",
    "ALLOWED_FISH_MODELS",
    "ALLOWED_LANGS",
    "ALLOWED_PROVIDERS",
    "ALLOWED_SPLIT_METHODS",
    "CloudTTSClient",
    "CloudTTSError",
    "DEFAULT_TEST_TEXT",
    "EMOTION_SLOTS",
    "GPTSoVITSClient",
    "GPTSoVITSError",
    "GPTSoVITSProcessManager",
    "QtAudioPlayer",
    "SentenceStreamSplitter",
    "VOICE_PACK_FILENAME",
    "VoiceAudioCache",
    "VoiceBridge",
    "VoiceController",
    "VoiceSettings",
    "WavAudio",
    "build_launch_command",
    "compute_rms_level",
    "export_voice_pack",
    "infer_voice_mood",
    "inspect_gptsovits_dir",
    "load_voice_pack",
    "parse_wav_pcm",
    "resolve_emotion_reference",
    "sanitize_for_tts",
    "split_sentences",
]
