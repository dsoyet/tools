# /// script
# requires-python = "==3.11.*"
# dependencies = [
#   "faster-whisper==1.2.1",
#   "nvidia-cublas-cu12==12.8.4.1",
#   "nvidia-cudnn-cu12==9.8.0.87",
#   "yt-dlp[default]",
# ]
# ///
"""Download a single YouTube video's audio and transcribe it on an NVIDIA GPU."""

import argparse
import json
import os
import sys
import sysconfig
import time
from pathlib import Path


def configure_cuda():
    """Expose CUDA DLLs installed in uv's own Python environment."""
    if os.name != "nt":
        raise RuntimeError("This configuration targets Windows x64.")

    site_packages = Path(sysconfig.get_paths()["purelib"])
    dll_dirs = [
        site_packages / "nvidia" / "cublas" / "bin",
        site_packages / "nvidia" / "cudnn" / "bin",
    ]
    missing = [str(p) for p in dll_dirs if not p.is_dir()]
    if missing:
        raise RuntimeError("CUDA DLL directories missing: " + ", ".join(missing))

    os.environ["PATH"] = os.pathsep.join(
        [str(p) for p in dll_dirs] + [os.environ.get("PATH", "")]
    )
    # Keep these handles alive throughout inference.
    return [os.add_dll_directory(str(p)) for p in dll_dirs]


def default_model_dir():
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return base / "Whisper" / "models"


def download_audio(url, output_root, cookies_from_browser=None):
    from yt_dlp import YoutubeDL

    options = {
        "format": "bestaudio/best",
        "outtmpl": str(output_root / "%(id)s" / "audio.%(ext)s"),
        "noplaylist": True,
        "windowsfilenames": True,
        "concurrent_fragment_downloads": 16,
    }
    if cookies_from_browser:
        browser, separator, profile = cookies_from_browser.partition(":")
        options["cookiesfrombrowser"] = (browser, profile if separator else None)

    with YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=True)
        if not info or info.get("_type") in {"playlist", "multi_video"}:
            raise RuntimeError("Expected a single video, not a playlist.")
        downloads = info.get("requested_downloads") or []
        filepath = next(
            (item["filepath"] for item in downloads if item.get("filepath")),
            None,
        )
        audio_path = Path(filepath or ydl.prepare_filename(info)).resolve()

    if not audio_path.is_file():
        raise FileNotFoundError(f"Downloaded file not found: {audio_path}")

    return audio_path, {
        "video_id": info.get("id"),
        "title": info.get("title"),
        "source_url": info.get("webpage_url") or url,
        "source_duration_seconds": info.get("duration"),
    }


def timestamp(seconds):
    milliseconds = max(0, round(seconds * 1000))
    hours, remainder = divmod(milliseconds, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    seconds, milliseconds = divmod(remainder, 1000)
    return f"{hours:02}:{minutes:02}:{seconds:02}.{milliseconds:03}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", help="YouTube URL or path to a local audio/video file")
    parser.add_argument("--language", default=None, help="Language code, e.g. zh or en; default: auto")
    parser.add_argument("--output-dir", type=Path, default=Path("data"), help="Output root (default: ./data)")
    parser.add_argument("--model-dir", type=Path, default=default_model_dir(), help="Persistent model cache")
    parser.add_argument("--cookies-from-browser", help="Optional logged-in browser, e.g. chrome or edge:Profile 1")
    args = parser.parse_args()

    args.output_dir = args.output_dir.expanduser().resolve()
    args.model_dir = args.model_dir.expanduser().resolve()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    args.model_dir.mkdir(parents=True, exist_ok=True)

    # Configure libraries before importing CTranslate2 or Faster-Whisper.
    dll_handles = configure_cuda()
    import ctranslate2
    from faster_whisper import WhisperModel

    count = ctranslate2.get_cuda_device_count()
    print(f"Python: {sys.executable}")
    print(f"Venv: {sys.prefix}")
    print(f"CUDA devices: {count}")
    print(f"Model cache: {args.model_dir}")
    if count < 1:
        raise RuntimeError("No CUDA device detected; check the NVIDIA driver.")

    if args.source.lower().startswith(("https://", "http://")):
        audio_path, metadata = download_audio(
            args.source, args.output_dir, args.cookies_from_browser
        )
        result_dir = audio_path.parent
    else:
        audio_path = Path(args.source).expanduser().resolve()
        if not audio_path.is_file():
            raise FileNotFoundError(audio_path)
        result_dir = args.output_dir / audio_path.stem
        metadata = {"title": audio_path.stem, "source_file": str(audio_path)}

    result_dir.mkdir(parents=True, exist_ok=True)
    print(f"Audio: {audio_path}")
    print("Loading large-v3 (CUDA/FP16)...", flush=True)
    model = WhisperModel(
        "large-v3",
        device="cuda",
        compute_type="float16",
        download_root=str(args.model_dir),
    )

    print("Transcribing...", flush=True)
    start = time.perf_counter()
    segments, info = model.transcribe(
        str(audio_path),
        language=args.language,
        beam_size=5,
        vad_filter=True,
        condition_on_previous_text=False,
    )
    result = []
    lines = []
    for segment in segments:
        text = segment.text.strip()
        item = {"start": segment.start, "end": segment.end, "text": text}
        result.append(item)
        line = f"[{timestamp(segment.start)} - {timestamp(segment.end)}] {text}"
        lines.append(line)
        print(line, flush=True)

    elapsed = time.perf_counter() - start
    txt_path = result_dir / "transcript.txt"
    json_path = result_dir / "transcript.json"

    txt_path.write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")
    payload = {
        **metadata,
        "audio_file": str(audio_path),
        "model": "large-v3",
        "device": "cuda",
        "compute_type": "float16",
        "language": info.language,
        "language_probability": info.language_probability,
        "duration_seconds": info.duration,
        "transcription_seconds": elapsed,
        "segments": result,
    }
    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    print(f"Transcription time: {elapsed:.2f} s")
    if elapsed > 0 and info.duration:
        print(f"Speed: {info.duration / elapsed:.1f}x real time")
    print(f"TXT: {txt_path}")
    print(f"JSON: {json_path}")
    # Retain the DLL handles until all CUDA operations complete.
    del dll_handles


if __name__ == "__main__":
    main()
