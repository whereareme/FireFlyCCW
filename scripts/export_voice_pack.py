"""Export the current local FireFlyCCW voice setup into a portable voice-pack folder (and optional .zip).

Usage:
    uv run --locked python scripts/export_voice_pack.py --output output/firefly-voice-pack --zip output/firefly-v4-voice-pack.zip
    uv run --locked python scripts/export_voice_pack.py --output output/firefly-voice-pack \
        --gpt D:\\path\\to\\firefly_v4-e8.ckpt --sovits D:\\path\\to\\firefly_v4_e8_s5680_l8.pth
"""

from __future__ import annotations

import argparse
import zipfile
from pathlib import Path

from fireflyccw.voice import VoiceSettings, export_voice_pack


def _zip_directory(source_dir: Path, zip_path: Path) -> Path:
    zip_path = zip_path.expanduser().resolve()
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    root_name = source_dir.name
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for file_path in sorted(source_dir.rglob("*")):
            if file_path.is_file():
                arcname = (Path(root_name) / file_path.relative_to(source_dir)).as_posix()
                zf.write(file_path, arcname)
    return zip_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Export a portable FireFlyCCW voice pack (voice-pack.json).")
    parser.add_argument(
        "--output",
        default="output/firefly-voice-pack",
        help="Destination folder for the exported voice pack (default: output/firefly-voice-pack).",
    )
    parser.add_argument("--name", default="流萤 v4 语音包", help="Display name written into voice-pack.json.")
    parser.add_argument("--model-version", default="v4", help="Model version label (e.g. v2, v3, v4).")
    parser.add_argument("--gpt", default="", help="Optional GPT (.ckpt) weight path override.")
    parser.add_argument("--sovits", default="", help="Optional SoVITS (.pth) weight path override.")
    parser.add_argument("--settings", default="", help="Optional path to voice-settings.json.")
    parser.add_argument("--zip", dest="zip_path", default="", help="Optional .zip output path.")
    args = parser.parse_args()

    vs = VoiceSettings(path=Path(args.settings) if args.settings else None)
    result = export_voice_pack(
        vs.effective_config(),
        args.output,
        name=args.name,
        model_version=args.model_version,
        gpt_weights_override=args.gpt,
        sovits_weights_override=args.sovits,
    )
    print(f"Exported voice pack to: {result['pack_dir']}")
    print(f"Manifest: {result['manifest_path']}")
    print(f"Includes weights: {result['has_weights']} | Emotion refs: {result['emotion_count']}")
    if args.zip_path:
        archive = _zip_directory(Path(result["pack_dir"]), Path(args.zip_path))
        size_mb = archive.stat().st_size / (1024 * 1024)
        print(f"Zipped voice pack to: {archive} ({size_mb:.2f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
