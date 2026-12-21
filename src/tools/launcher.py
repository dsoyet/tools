import subprocess
import sys
from pathlib import Path


def run(script):
    path = Path(__file__).with_name(script)

    raise SystemExit(subprocess.call([
        "uv",
        "run",
        "--script",
        str(path),
        *sys.argv[1:],
    ]))


def youtube_transcribe():
    run("youtube_transcribe.py")


def whisperjav():
    run("whisperjav.py")


def zhihu_fetch():
    run("zhihu_fetch.py")
