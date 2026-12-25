# /// script
# requires-python = ">=3.13,<3.14"
# dependencies = [
#   "whisperjav[cli,qwen,translate,whisperseg,cu128] @ git+https://github.com/meizhong986/WhisperJAV.git@v1.10.4",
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

local = Path(os.environ["LOCALAPPDATA"])

os.environ.setdefault(
    "HF_HOME", str(local / "HuggingFace")
)
os.environ.setdefault(
    "HF_HUB_CACHE", str(local / "Whisper" / "models")
)
os.environ.setdefault(
    "XDG_CACHE_HOME", str(local / "Cache")
)
os.environ.setdefault(
    "TORCH_HOME", str(local / "Cache" / "Torch")
)
os.environ.setdefault(
    "MODELSCOPE_CACHE", str(local / "Cache" / "ModelScope")
)


def main():
    args = sys.argv[1:]

    if args and args[0] == "translate":
        module = "whisperjav.translate.cli"
        args = args[1:]
    else:
        from whisperjav.installer.cublas12 import write_stack

        write_stack("cu128")
        module = "whisperjav.main"

    result = subprocess.run([
        sys.executable,
        "-X", "utf8",
        "-m", module,
        *args,
    ], check=False)

    raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
