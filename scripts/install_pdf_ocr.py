"""Install the optional offline Korean PDF OCR runtime in the Notes Desk worker."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from korean_pdf_ocr import REC_SHA, RUNTIME


VERSION = "3.10.1"
WHEEL_SHA = "2ee479ab844a802aaffb22b8dd3ae05b5a5f73094578cfdd533c16bf8431a31d"
MODEL = "korean_PP-OCRv5_rec_mobile.onnx"
MODEL_URL = f"https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv5/rec/{MODEL}"


def download(url, path, expected):
    with urlopen(url, timeout=90) as src, path.open("wb") as dst:
        shutil.copyfileobj(src, dst)
    if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise RuntimeError(f"Checksum failed for {path.name}")


def install(runtime, python):
    runtime.mkdir(parents=True, exist_ok=True)
    with (
        (runtime / ".install.lock").open("a") as lock,
        TemporaryDirectory(dir=runtime) as temp,
    ):
        fcntl.flock(lock, fcntl.LOCK_EX)
        marker = runtime / "ready"
        worker = runtime / "venv/bin/python"
        helper = Path(__file__).with_name("korean_pdf_ocr.py")
        if marker.is_file():
            subprocess.run(
                [worker, "-B", helper, runtime], stdin=subprocess.DEVNULL, check=True
            )
            return
        with urlopen(
            f"https://pypi.org/pypi/rapidocr/{VERSION}/json", timeout=30
        ) as src:
            wheel = next(
                f for f in json.load(src)["urls"] if f["filename"].endswith(".whl")
            )
        package = Path(temp) / Path(wheel["filename"]).name
        download(wheel["url"], package, WHEEL_SHA)
        uv = shutil.which("uv")
        if not worker.exists():
            if uv:
                subprocess.run(
                    [uv, "venv", "--python", python, runtime / "venv"], check=True
                )
            else:
                subprocess.run([python, "-m", "venv", runtime / "venv"], check=True)
        pip = (
            [uv, "pip", "install", "--python", worker]
            if uv
            else [worker, "-m", "pip", "install"]
        )
        subprocess.run(
            [
                *pip,
                "--index-url",
                "https://pypi.org/simple",
                package,
                "onnxruntime==1.32.0",
            ],
            check=True,
        )
        download(MODEL_URL, Path(temp) / MODEL, REC_SHA)
        os.replace(Path(temp) / MODEL, runtime / MODEL)
        subprocess.run(
            [worker, "-B", helper, runtime], stdin=subprocess.DEVNULL, check=True
        )
        marker.touch()
    print(f"Korean PDF OCR ready: {runtime}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    default_root = (
        Path(os.environ.get("NOTES_DESK_DATA_DIR", "/opt/data")) / "runtime" / RUNTIME
    )
    parser.add_argument(
        "--runtime",
        type=Path,
        default=Path(os.environ.get("NOTES_DESK_OCR_RUNTIME") or default_root),
    )
    parser.add_argument("--python", default=sys.executable)
    args = parser.parse_args()
    install(args.runtime.resolve(), args.python)
