# /// script
# requires-python = "==3.11.*"
# dependencies = [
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
"""Benchmark SenseVoice-Small on one local audio file (Windows CUDA/CPU)."""

import argparse
import importlib.metadata
import json
import os
import re
import sys
import time
import unicodedata
from pathlib import Path

MODEL_ID = "iic/SenseVoiceSmall"
SAMPLE_RATE = 16000


def decode_audio(path):
    """Decode original WAV/M4A/WebM/etc to mono 16 kHz float32 using PyAV."""
    import av
    import numpy as np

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
    return np.ascontiguousarray(np.concatenate(chunks), dtype=np.float32)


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


def default_model_cache():
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return base / "FunASR" / "models"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", type=Path, help="Path to a local audio/video file")
    parser.add_argument("--language", default="zh", choices=["zh", "yue", "en", "ja", "ko", "auto"])
    parser.add_argument("--device", default="cuda:0", choices=["cuda:0", "cpu"])
    parser.add_argument("--model-cache", type=Path, default=default_model_cache())
    parser.add_argument("--batch-size-s", type=int, default=60, help="VAD batch duration budget")
    parser.add_argument("--no-timestamps", action="store_true", help="Disable timestamp generation")
    parser.add_argument("--reference", type=Path, help="Optional human reference TXT for CER")
    parser.add_argument("--start", type=float, default=0, help="Clip start in seconds")
    parser.add_argument("--duration", type=float, help="Optional clip duration in seconds")
    args = parser.parse_args()

    if args.start < 0 or (args.duration is not None and args.duration <= 0):
        parser.error("--start must be nonnegative and --duration must be positive.")
    if args.batch_size_s <= 0:
        parser.error("--batch-size-s must be positive.")
    audio_path = args.audio.expanduser().resolve(strict=True)
    if not audio_path.is_file():
        parser.error("Audio path must be a file.")

    # Cache model weights outside uv's disposable Python environment.
    model_cache = args.model_cache.expanduser().resolve()
    model_cache.mkdir(parents=True, exist_ok=True)
    os.environ["MODELSCOPE_CACHE"] = str(model_cache)

    import torch
    from funasr import AutoModel

    is_cuda = args.device.startswith("cuda")
    if is_cuda and not torch.cuda.is_available():
        raise RuntimeError("PyTorch CUDA is unavailable. Check NVIDIA driver and the installed torch wheel.")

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
    print(f"Decoding: {audio_path}", flush=True)
    start = time.perf_counter()
    full_audio = decode_audio(audio_path)
    decode_time = time.perf_counter() - start
    first_sample = round(args.start * SAMPLE_RATE)
    last_sample = len(full_audio)
    if args.duration is not None:
        last_sample = min(last_sample, first_sample + round(args.duration * SAMPLE_RATE))
    if first_sample >= last_sample:
        parser.error("Requested clip is outside the decoded audio.")
    waveform = full_audio[first_sample:last_sample]
    audio_duration = len(waveform) / SAMPLE_RATE
    print(f"Audio duration: {audio_duration:.2f} s (clip start {args.start:.2f} s)", flush=True)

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

    print("Transcribing...", flush=True)
    sync()
    start = time.perf_counter()
    results = model.generate(
        input=waveform,
        fs=SAMPLE_RATE,
        cache={},
        language=args.language,
        use_itn=True,
        batch_size_s=args.batch_size_s,
        merge_vad=True,
        merge_length_s=15,
        output_timestamp=not args.no_timestamps,
    )
    sync()
    inference_time = time.perf_counter() - start

    if not isinstance(results, list) or not results or not isinstance(results[0], dict):
        raise RuntimeError(f"Unexpected SenseVoice output: {results!r}")
    text = "\n".join(clean_text(item.get("text", "")) for item in results)
    speed = audio_duration / inference_time if inference_time > 0 else None

    # Keep results separate from the Faster-Whisper transcripts.
    name = audio_path.stem
    if args.start or args.duration is not None:
        name += f".clip-{first_sample}-{last_sample}"
    txt_path = audio_path.with_name(name + ".sensevoice.txt")
    json_path = audio_path.with_name(name + ".sensevoice.json")

    report = {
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

    if args.reference:
        reference = args.reference.read_text(encoding="utf-8-sig")
        report["accuracy"] = calculate_cer(reference, text)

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
    if "accuracy" in report:
        print(f"CER:            {report['accuracy']['cer']:.2%}")
    else:
        print("CER:            not measured (provide a human transcript with --reference)")
    print(f"TXT: {txt_path}")
    print(f"JSON: {json_path}")


if __name__ == "__main__":
    main()
