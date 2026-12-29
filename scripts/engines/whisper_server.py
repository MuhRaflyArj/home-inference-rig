#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "faster-whisper>=1.1,<2",
#   "ctranslate2>=4.5,<5",
#   "onnxruntime>=1.18",
#   "fastapi>=0.110",
#   "uvicorn>=0.29",
#   "python-multipart>=0.0.9",
# ]
# ///

from __future__ import annotations

import argparse
import os
import sys
import tempfile

import ctranslate2
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from faster_whisper import WhisperModel

VALID_FORMATS = ("json", "text", "verbose_json")


def resolve_device(requested: str) -> str:
    if requested != "auto":
        return requested
    return "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"


def load_model(model_dir: str | None, model_size: str, device: str, compute_type: str) -> WhisperModel:
    source = model_dir if model_dir and os.path.isfile(os.path.join(model_dir, "model.bin")) else model_size
    print(f"[whisper] loading {source} on {device} ({compute_type})", file=sys.stderr, flush=True)
    return WhisperModel(source, device=device, compute_type=compute_type)


def parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None:
        return default
    return raw.strip().lower() in ("true", "1", "yes", "on")


def build_app(model: WhisperModel) -> FastAPI:
    app = FastAPI(title="faster-whisper")

    @app.get("/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.post("/v1/audio/transcriptions")
    async def transcriptions(request: Request):
        form = await request.form()
        upload = form.get("file")
        if not hasattr(upload, "read"):
            return JSONResponse({"error": "missing file field"}, status_code=400)

        fmt = str(form.get("response_format") or "json").strip().lower()
        if fmt not in VALID_FORMATS:
            return JSONResponse({"error": f"response_format must be one of {VALID_FORMATS}"}, status_code=400)

        granularities = set(
            str(v).strip().lower()
            for key in ("timestamp_granularities[]", "timestamp_granularities")
            for v in form.getlist(key)
        )
        try:
            temperature = float(form.get("temperature")) if form.get("temperature") else 0.0
        except (TypeError, ValueError):
            temperature = 0.0

        tmp_path: str | None = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
                tmp.write(await upload.read())
                tmp_path = tmp.name

            segments, info = model.transcribe(
                tmp_path,
                language=str(form.get("language")) if form.get("language") else None,
                prompt=str(form.get("prompt")) if form.get("prompt") else None,
                temperature=temperature,
                word_timestamps="word" in granularities,
                vad_filter=parse_bool(form.get("vad_filter"), default=True),
            )
            segment_list = list(segments)
            text = "".join(s.text for s in segment_list).strip()
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=500)
        finally:
            if tmp_path:
                os.unlink(tmp_path)

        if fmt == "text":
            return PlainTextResponse(text)
        if fmt == "json":
            return {"text": text}

        words = [
            {"word": w["word"], "start": w["start"], "end": w["end"]}
            for seg in segment_list
            for w in (seg.words or [])
        ]
        return {
            "task": "transcribe",
            "language": info.language,
            "duration": info.duration,
            "text": text,
            "segments": [
                {
                    "id": seg.id,
                    "seek": seg.seek,
                    "start": seg.start,
                    "end": seg.end,
                    "text": seg.text,
                    "tokens": seg.tokens,
                    "temperature": seg.temperature,
                    "avg_logprob": seg.avg_logprob,
                    "compression_ratio": seg.compression_ratio,
                    "no_speech_prob": seg.no_speech_prob,
                }
                for seg in segment_list
            ],
            "words": words,
        }

    return app


def main() -> None:
    parser = argparse.ArgumentParser(prog="whisper_server.py")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--model-dir", default=None, help="Local CT2 directory (model.bin) from models.sh")
    parser.add_argument("--model-size", default="large-v3-turbo", help="faster-whisper registry size if no local model.bin")
    parser.add_argument("--device", choices=("auto", "cpu", "cuda"), default="auto")
    parser.add_argument("--compute-type", choices=("float16", "int8"), default="float16")
    args = parser.parse_args()

    device = resolve_device(args.device)
    model = load_model(args.model_dir, args.model_size, device, args.compute_type)
    print(f"[whisper] listening on {args.host}:{args.port}", file=sys.stderr, flush=True)
    uvicorn.run(build_app(model), host=args.host, port=args.port)


if __name__ == "__main__":
    main()
