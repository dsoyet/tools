# /// script
# requires-python = ">=3.13,<3.14"
# dependencies = [
#   "whisperjav[cli,qwen,translate,whisperseg,cu128] @ git+https://github.com/dsoyet/WhisperJAV.git@3af7dda3a714537a4f41ad4003204bee696d3f9b",
#   "torch==2.11.0+cu128",
#   "torchaudio==2.11.0+cu128",
#   "transformers==5.20.1",
# ]
#
# [[tool.uv.index]]
# name = "pytorch-cu128"
# url = "https://download.pytorch.org/whl/cu128"
# explicit = true
#
# [tool.uv.sources]
# torch = { index = "pytorch-cu128" }
# torchaudio = { index = "pytorch-cu128" }
# ///

import os
import subprocess
import sys
from pathlib import Path


def model_cache_env():
    data_home = os.environ.get("XDG_DATA_HOME")
    base = (
        Path(data_home).expanduser() if data_home else Path.home() / ".local" / "share"
    )
    models = base / "models"
    huggingface = models / "huggingface"
    return {
        "HF_HOME": str(huggingface),
        "HF_HUB_CACHE": str(huggingface / "hub"),
        "TORCH_HOME": str(models / "torch"),
        "MODELSCOPE_CACHE": str(models / "modelscope"),
        # openai-whisper stores its checkpoints in $XDG_CACHE_HOME/whisper.
        "XDG_CACHE_HOME": str(models / "openai-whisper"),
    }


def main():
    args = sys.argv[1:]

    if args and args[0] == "translate":
        module = "whisperjav.translate.cli"
        args = args[1:]
    else:
        # Keep this script from shadowing the installed whisperjav package.
        if not sys.flags.safe_path:
            sys.path.pop(0)
        from whisperjav.installer.cublas12 import write_stack

        write_stack("cu128")
        module = "whisperjav.main"

    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.update(model_cache_env())
    result = subprocess.run(
        [
            sys.executable,
            "-P",
            "-X",
            "utf8",
            "-m",
            module,
            *args,
        ],
        env=env,
        check=False,
    )

    raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
