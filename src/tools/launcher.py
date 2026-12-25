import os
import subprocess
import sys
from pathlib import Path


def run(script):
    path = Path(__file__).with_name(script)

    env = os.environ.copy()
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")

    raise SystemExit(
        subprocess.call(
            [
                "uv",
                "run",
                "--script",
                str(path),
                *sys.argv[1:],
            ],
            env=env,
        )
    )


def youtube_transcribe():
    run("youtube_transcribe.py")


def whisperjav():
    run("whisperjav.py")


def zhihu_fetch():
    run("zhihu_fetch.py")
