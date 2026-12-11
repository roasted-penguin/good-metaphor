"""e5 보조 프로세스가 쓰는 모델 파일 받기(T-241). 도커 빌드가 부르고, 로컬에서도 쓸 수 있다.

    python e5/fetch_model.py <폴더>     # <폴더>/tokenizer.json, tokenizer_config.json, onnx/model_quantized.onnx

확장이 받는 것과 같은 Hugging Face 파일(Xenova/multilingual-e5-base)을 커밋 하나로 고정해 받고, sha256이 다르면 멈춘다.
sha256은 확장 평가 도구(transformers.js)가 받아 둔 파일과 Hugging Face의 X-Linked-ETag로 2026-12-12에 확인한 값이다.
이미 있고 해시가 맞는 파일은 다시 받지 않는다.
"""
from __future__ import annotations

import hashlib
import sys
import urllib.request
from pathlib import Path

REPO = "Xenova/multilingual-e5-base"
REVISION = "1ec9243030a27d1a115d5c340572074c125b58b2"
FILES = {
    "tokenizer.json": "62c24cdc13d4c9952d63718d6c9fa4c287974249e16b7ade6d5a85e7bbb75626",
    "tokenizer_config.json": "efb5c0d09722e5fe59a462cd2a9976ee216d55b037597d997cd3fe833216da15",
    "onnx/model_quantized.onnx": "df7a9a29309e3ad491e1783adf8baee710262cc06079c7cbab63c630277fac94",
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch(dest: Path) -> None:
    for name, want in FILES.items():
        out = dest / name
        if out.is_file() and sha256(out) == want:
            print(f"있음 {name}")
            continue
        out.parent.mkdir(parents=True, exist_ok=True)
        url = f"https://huggingface.co/{REPO}/resolve/{REVISION}/{name}"
        tmp = out.with_suffix(out.suffix + ".part")
        print(f"받는 중 {name}")
        with urllib.request.urlopen(url, timeout=120) as r, tmp.open("wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        got = sha256(tmp)
        if got != want:
            tmp.unlink()
            sys.exit(f"{name}의 sha256이 달라요: {got} (기대 {want})")
        tmp.replace(out)


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("쓰는 법: python e5/fetch_model.py <폴더>")
    fetch(Path(sys.argv[1]))
