# /// script
# requires-python = "==3.11.*"
# dependencies = [
#   "faster-whisper==1.2.1",
#   "nvidia-cublas-cu12==12.8.4.1",
#   "nvidia-cudnn-cu12==9.8.0.87; sys_platform == 'win32'",
#   "nvidia-cudnn-cu12==9.10.2.21; sys_platform == 'linux' and platform_machine == 'x86_64'",
#   "yt-dlp[default]",
#   "funasr==1.4.18",
#   "modelscope",
#   "torch==2.8.0",
#   "torchaudio==2.8.0",
#   "av",
#   "numpy",
#   "rapidfuzz",
# ]
#
# [tool.uv.sources]
# torch = { index = "pytorch-cu128" }
# torchaudio = { index = "pytorch-cu128" }
#
# [[tool.uv.index]]
# name = "pytorch-cu128"
# url = "https://download.pytorch.org/whl/cu128"
# explicit = true
# ///
"""Download or transcribe a single audio/video file with Faster-Whisper or SenseVoice."""

import argparse
import importlib.metadata
import json
import os
import re
import sys
import sysconfig
import time
import unicodedata
from contextlib import contextmanager
from io import TextIOWrapper
from pathlib import Path
from urllib.parse import urlsplit

MODEL_ID = "iic/SenseVoiceSmall"
SAMPLE_RATE = 16000


@contextmanager
def timed_stage(label):
    print(f"{label}...", flush=True)
    start = time.perf_counter()
    yield
    print(f"{label}: {time.perf_counter() - start:.2f} s", flush=True)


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


def default_model_dir(model):
    data_home = os.environ.get("XDG_DATA_HOME")
    base = (
        Path(data_home).expanduser() if data_home else Path.home() / ".local" / "share"
    )
    models = base / "models"
    if model == "sensevoice":
        return models / "modelscope"
    return models / "huggingface" / "hub"


def browser_cookies(url, browser_spec):
    if browser_spec is not None:
        if not browser_spec:
            return None
        browser, _, profile = browser_spec.partition(":")
        return browser, profile or None

    local = os.environ.get("LOCALAPPDATA")
    host = urlsplit(url).hostname or ""
    if (
        os.name == "nt"
        and local
        and (host in {"youtu.be", "youtube.com"} or host.endswith(".youtube.com"))
    ):
        profile = Path(local) / "115Chrome" / "User Data" / "Default"
        if profile.is_dir():
            return "chrome", str(profile)
    return None


def download_audio(url, output_root, cookies_from_browser=None):
    from yt_dlp import YoutubeDL

    options = {
        "format": "bestaudio/best",
        "outtmpl": str(output_root / "%(id)s" / "audio.%(ext)s"),
        "noplaylist": True,
        "windowsfilenames": True,
        "concurrent_fragment_downloads": 16,
    }
    cookies = browser_cookies(url, cookies_from_browser)
    if cookies:
        options["cookiesfrombrowser"] = cookies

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


def decode_audio(path):
    """Decode original WAV/M4A/WebM/etc to mono 16 kHz float32 using PyAV."""
    with timed_stage("Importing PyAV and NumPy"):
        import av
        import numpy as np

    print(f"Decoding: {path}", flush=True)
    start = time.perf_counter()
    chunks = []
    resampler = av.AudioResampler(format="fltp", layout="mono", rate=SAMPLE_RATE)
    with av.open(str(path)) as container:
        if not container.streams.audio:
            raise ValueError(f"No audio stream found in {path}")
        for frame in container.decode(audio=0):
            # Ignore discontinuous container timestamps during resampling.
            frame.pts = None
            for output in resampler.resample(frame):
                chunks.append(output.to_ndarray().reshape(-1))
        for output in resampler.resample(None):
            chunks.append(output.to_ndarray().reshape(-1))
    if not chunks:
        raise ValueError("No audio samples decoded.")
    waveform = np.ascontiguousarray(np.concatenate(chunks), dtype=np.float32)
    return waveform, time.perf_counter() - start


def clean_text(text):
    """Remove SenseVoice metadata tokens, keeping actual recognized text."""
    return re.sub(r"<\|[^|]*\|>", "", str(text)).strip()


def normalize_for_cer(text):
    """Ignore punctuation, whitespace and case; retain letters/digits/Chinese."""
    normalized = unicodedata.normalize("NFKC", clean_text(text)).casefold()
    return "".join(c for c in normalized if c.isalnum())


def calculate_cer(reference, hypothesis):
    from rapidfuzz.distance import Levenshtein

    ref = normalize_for_cer(reference)
    hyp = normalize_for_cer(hypothesis)
    if not ref:
        raise ValueError("The normalized reference text is empty.")
    edits = Levenshtein.distance(ref, hyp)
    return {
        "reference_characters": len(ref),
        "hypothesis_characters": len(hyp),
        "edit_distance": edits,
        "cer": edits / len(ref),
    }


def json_default(value):
    if hasattr(value, "tolist"):
        return value.tolist()
    if hasattr(value, "item"):
        return value.item()
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f"Cannot serialize {type(value).__name__}")


def transcribe_whisper(args, audio_path, metadata, result_dir):
    # Configure libraries before importing CTranslate2 or Faster-Whisper.
    os.environ["HF_HUB_CACHE"] = str(args.model_dir)
    dll_handles = configure_cuda()
    with timed_stage("Importing CTranslate2 and Faster-Whisper"):
        import ctranslate2
        from faster_whisper import WhisperModel
        from faster_whisper.audio import decode_audio as decode_whisper
        from faster_whisper.utils import download_model

    count = ctranslate2.get_cuda_device_count()
    print(f"Python: {sys.executable}")
    print(f"Venv: {sys.prefix}")
    print(f"CUDA devices: {count}")
    print(f"Model cache: {args.model_dir}")
    if count < 1:
        raise RuntimeError("No CUDA device detected; check the NVIDIA driver.")

    print(f"Audio: {audio_path}")
    print("Loading large-v3 (CUDA/FP16)...", flush=True)
    start = time.perf_counter()
    # Any cache-only lookup failure falls back to normal model resolution/download.
    try:
        model_source = download_model(
            "large-v3",
            local_files_only=True,
            cache_dir=str(args.model_dir),
        )
    except Exception:  # noqa: BLE001
        model_source = "large-v3"
    model = WhisperModel(
        model_source,
        device="cuda",
        compute_type="float16",
        download_root=str(args.model_dir),
    )

    print(
        f"Model loading: {time.perf_counter() - start:.2f} s ({model.model.device})",
        flush=True,
    )
    start = time.perf_counter()
    with timed_stage("Decoding audio"):
        audio = decode_whisper(str(audio_path), sampling_rate=SAMPLE_RATE)
    print("Transcribing...", flush=True)
    inference_start = time.perf_counter()
    segments, info = model.transcribe(
        audio,
        language=None if args.language == "auto" else args.language,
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
    print(f"Inference: {time.perf_counter() - inference_start:.2f} s", flush=True)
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


def transcribe_sensevoice(args, audio_path, metadata, result_dir):
    # Cache model weights outside uv's disposable Python environment.
    model_cache = args.model_dir
    model_cache.mkdir(parents=True, exist_ok=True)
    os.environ["MODELSCOPE_CACHE"] = str(model_cache)

    with timed_stage("Importing PyTorch"):
        import torch
        import torch.version
    with timed_stage("Importing FunASR"):
        from funasr import AutoModel

    is_cuda = args.device.startswith("cuda")
    if is_cuda and not torch.cuda.is_available():
        raise RuntimeError(
            "PyTorch CUDA is unavailable. Check NVIDIA driver and the installed torch wheel."
        )

    print(f"Python: {sys.executable}", flush=True)
    print(f"Venv: {sys.prefix}", flush=True)
    print(f"FunASR: {importlib.metadata.version('funasr')}", flush=True)
    print(f"PyTorch: {torch.__version__}", flush=True)
    print(f"CUDA runtime: {torch.version.cuda}", flush=True)
    print(f"Device: {torch.cuda.get_device_name(0) if is_cuda else 'CPU'}", flush=True)
    print(f"Model cache: {model_cache}", flush=True)

    def sync():
        if is_cuda:
            torch.cuda.synchronize()

    # Decode before measuring generation; report decoding separately.
    full_audio, decode_time = decode_audio(audio_path)
    print(f"Audio decoding: {decode_time:.2f} s", flush=True)
    first_sample = round(args.start * SAMPLE_RATE)
    last_sample = len(full_audio)
    if args.duration is not None:
        last_sample = min(
            last_sample, first_sample + round(args.duration * SAMPLE_RATE)
        )
    if first_sample >= last_sample:
        raise ValueError("Requested clip is outside the decoded audio.")
    waveform = full_audio[first_sample:last_sample]
    audio_duration = len(waveform) / SAMPLE_RATE
    print(
        f"Audio duration: {audio_duration:.2f} s (clip start {args.start:.2f} s)",
        flush=True,
    )

    print("Loading SenseVoice-Small + FSMN-VAD...", flush=True)
    sync()
    start = time.perf_counter()
    model = AutoModel(
        model=MODEL_ID,
        vad_model="fsmn-vad",
        vad_kwargs={"max_single_segment_time": 30000},
        device=args.device,
        disable_update=True,
        trust_remote_code=False,
    )
    sync()
    load_time = time.perf_counter() - start
    print(f"Model loading: {load_time:.2f} s", flush=True)
    for name, module in (("SenseVoice", model.model), ("FSMN-VAD", model.vad_model)):
        device = next(module.parameters()).device
        print(f"{name} device: {device}", flush=True)
        if device != torch.device(args.device):
            raise RuntimeError(f"Expected {name} on {args.device}, got {device}")

    print("Transcribing...", flush=True)
    start = time.perf_counter()
    results = model.generate(
        input=waveform,
        fs=SAMPLE_RATE,
        cache={},
        language=args.language,
        use_itn=True,
        batch_size_s=args.batch_size_s or 60,
        merge_vad=True,
        merge_length_s=15,
        output_timestamp=not args.no_timestamps,
    )
    sync()
    inference_time = time.perf_counter() - start
    print(f"Inference: {inference_time:.2f} s", flush=True)

    if not isinstance(results, list) or not results or not isinstance(results[0], dict):
        raise RuntimeError(f"Unexpected SenseVoice output: {results!r}")
    text = "\n".join(clean_text(item.get("text", "")) for item in results)
    speed = audio_duration / inference_time if inference_time > 0 else None

    # Keep results separate from the Faster-Whisper transcripts.
    name = "transcript"
    if args.start or args.duration is not None:
        name += f".clip-{first_sample}-{last_sample}"
    txt_path = result_dir / (name + ".sensevoice.txt")
    json_path = result_dir / (name + ".sensevoice.json")

    report: dict[str, object] = {
        **metadata,
        "audio_file": str(audio_path),
        "model": MODEL_ID,
        "funasr_version": importlib.metadata.version("funasr"),
        "torch_version": torch.__version__,
        "device": args.device,
        "language": args.language,
        "source_file": str(audio_path),
        "clip_start_seconds": args.start,
        "timestamp_units": "milliseconds relative to the input clip when returned by FunASR",
        "audio_duration_seconds": audio_duration,
        "audio_decode_seconds": decode_time,
        "model_load_seconds": load_time,
        "inference_seconds": inference_time,
        "real_time_factor": inference_time / audio_duration,
        "realtime_multiplier": speed,
        "output_timestamp": not args.no_timestamps,
        "text": text,
        "raw_results": results,
    }

    accuracy = None
    if args.reference:
        reference = args.reference.read_text(encoding="utf-8-sig")
        accuracy = calculate_cer(reference, text)
        report["accuracy"] = accuracy

    txt_path.write_text(text + "\n", encoding="utf-8")
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=json_default) + "\n",
        encoding="utf-8",
    )

    print("\n--- Transcript ---\n" + text, flush=True)
    print("\n--- Benchmark ---")
    print(f"Audio duration: {audio_duration:.2f} s")
    print(f"Audio decoding: {decode_time:.2f} s")
    print(f"Model loading:  {load_time:.2f} s (includes downloads if uncached)")
    print(f"Inference:      {inference_time:.2f} s (VAD + ASR + requested timestamps)")
    print(f"RTF:            {inference_time / audio_duration:.4f}")
    if speed is not None:
        print(f"Speed:          {speed:.1f}x real time")
    if accuracy is not None:
        print(f"CER:            {accuracy['cer']:.2%}")
    else:
        print(
            "CER:            not measured (provide a human transcript with --reference)"
        )
    print(f"TXT: {txt_path}")
    print(f"JSON: {json_path}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "source", help="YouTube URL or path to a local audio/video file"
    )
    parser.add_argument(
        "--model",
        choices=["large-v3", "sensevoice"],
        default="large-v3",
        help="Recognition model (default: large-v3)",
    )
    parser.add_argument(
        "--language",
        help="Language code; defaults to auto (large-v3) or zh (sensevoice)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("data"),
        help="Output root (default: ./data)",
    )
    parser.add_argument(
        "--model-dir",
        "--model-cache",
        type=Path,
        help="Persistent model cache (default depends on the selected model)",
    )
    cookies = parser.add_mutually_exclusive_group()
    cookies.add_argument(
        "--cookies-from-browser",
        help="Browser[:profile] for downloads (default: 115 on Windows for YouTube if present)",
    )
    cookies.add_argument(
        "--no-cookies",
        dest="cookies_from_browser",
        action="store_const",
        const="",
        help="Disable browser cookies for downloads",
    )
    sense = parser.add_argument_group("SenseVoice options")
    sense.add_argument("--device", default="cuda:0", choices=["cuda:0", "cpu"])
    sense.add_argument(
        "--batch-size-s", type=int, help="VAD batch duration budget (default: 60)"
    )
    sense.add_argument(
        "--no-timestamps", action="store_true", help="Disable timestamp generation"
    )
    sense.add_argument(
        "--reference", type=Path, help="Optional human reference TXT for CER"
    )
    sense.add_argument("--start", type=float, default=0, help="Clip start in seconds")
    sense.add_argument(
        "--duration", type=float, help="Optional clip duration in seconds"
    )
    args = parser.parse_args()

    if args.model == "sensevoice":
        args.language = args.language or "zh"
        if args.language not in {"zh", "yue", "en", "ja", "ko", "auto"}:
            parser.error("SenseVoice supports zh, yue, en, ja, ko, and auto.")
        if args.start < 0 or (args.duration is not None and args.duration <= 0):
            parser.error("--start must be nonnegative and --duration must be positive.")
        if args.batch_size_s is not None and args.batch_size_s <= 0:
            parser.error("--batch-size-s must be positive.")
    elif (
        args.device != "cuda:0"
        or args.batch_size_s is not None
        or args.no_timestamps
        or args.reference is not None
        or args.start != 0
        or args.duration is not None
    ):
        parser.error("SenseVoice options require --model sensevoice.")

    args.output_dir = args.output_dir.expanduser().resolve()
    args.model_dir = (
        (args.model_dir or default_model_dir(args.model)).expanduser().resolve()
    )
    args.output_dir.mkdir(parents=True, exist_ok=True)
    args.model_dir.mkdir(parents=True, exist_ok=True)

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
    if args.model == "sensevoice":
        transcribe_sensevoice(args, audio_path, metadata, result_dir)
    else:
        transcribe_whisper(args, audio_path, metadata, result_dir)


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUTF8", "1")
    if "PYTHONIOENCODING" not in os.environ:
        os.environ["PYTHONIOENCODING"] = "utf-8"
        for stream in (sys.stdin, sys.stdout, sys.stderr):
            if isinstance(stream, TextIOWrapper):
                stream.reconfigure(encoding="utf-8", errors=stream.errors)
    main()
