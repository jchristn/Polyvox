"""CLI and production HTTP entry points."""

import argparse
import json
import logging
import os
import signal
from dataclasses import replace
from pathlib import Path

from .config import DEVICES, Settings, boolean
from .errors import TranscriberError
from .output import validate_output, write_output
from .service import TranscriptionService


def parser():
    result = argparse.ArgumentParser(description="Streaming transcription and diarization")
    result.add_argument("--input")
    result.add_argument("--output-json")
    result.add_argument("--output-txt")
    result.add_argument("--output-srt", help="Write SubRip subtitles")
    result.add_argument("--output-vtt", help="Write WebVTT subtitles")
    result.add_argument("--device", choices=DEVICES)
    result.add_argument("--model", dest="model_path")
    result.add_argument("--diarize", action=argparse.BooleanOptionalAction, default=None)
    result.add_argument("--include-audio", action=argparse.BooleanOptionalAction, default=None)
    result.add_argument(
        "--include-words",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Add word times to JSON segments",
    )
    result.add_argument(
        "--per-channel",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Transcribe each audio channel separately",
    )
    result.add_argument("--diarization-model")
    result.add_argument("--runtime-dir")
    result.add_argument("--doctor", action="store_true", help="Check local prerequisites")
    return result


def main(argv=None):
    logging.addLevelName(logging.WARNING, "WARN")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    try:
        settings = Settings.from_env()
        if boolean(os.environ.get("API_MODE", "false")):
            from waitress import serve

            from .api import create_app
            from .process import shutdown

            def stop(signum, frame):
                shutdown()
                raise SystemExit(0)

            signal.signal(signal.SIGTERM, stop)
            signal.signal(signal.SIGINT, stop)
            # Start even with a missing model so liveness and diagnostic readiness work.
            app = create_app(settings)
            try:
                serve(
                    app,
                    ident="Polyvox",
                    host=os.environ.get("HOST", "127.0.0.1"),
                    port=int(os.environ.get("PORT", "8000")),
                    threads=max(4, settings.max_pending + 3),
                    max_request_body_size=settings.max_upload_bytes,
                    connection_limit=64,
                )
            finally:
                shutdown()
            return 0
        args = parser().parse_args(argv)
        updates = {
            name: getattr(args, name)
            for name in (
                "device",
                "model_path",
                "diarization_model",
                "runtime_dir",
                "include_audio",
                "include_words",
                "per_channel",
            )
            if getattr(args, name) is not None
        }
        if args.diarize is not None:
            updates["diarization"] = args.diarize
        settings = replace(settings, **updates)
        settings.check()
        if args.doctor:
            print(
                json.dumps(
                    {
                        "status": "ready",
                        "device": settings.device,
                        "scope": "local-prerequisites; run hardware tests to verify acceleration",
                    }
                )
            )
            return 0
        subtitles = args.output_srt is not None or args.output_vtt is not None
        if not args.input or not (subtitles or (args.output_json and args.output_txt)):
            raise ValueError(
                "--input, --output-json, and --output-txt are required; "
                "--output-srt or --output-vtt can replace the two output files"
            )
        outputs = [args.output_json, args.output_txt, args.output_srt, args.output_vtt]
        if "" in outputs:
            raise ValueError("Output paths must not be empty")
        if args.output_json is None:
            # Clips and word times need a structured file to carry them.
            validate_output("text" if args.output_txt else "srt", settings)
        source = Path(args.input)
        if not source.is_file():
            raise ValueError(f"Input is not a file: {source}")
        if source.stat().st_size > settings.max_upload_bytes:
            raise ValueError("Input exceeds MAX_UPLOAD_BYTES")
        targets = [Path(path).resolve() for path in outputs if path is not None]
        if source.resolve() in targets or len(set(targets)) != len(targets):
            raise ValueError("Input and output paths must be distinct files")
        # Subtitles need word times even when the JSON output should omit them.
        job = replace(settings, include_words=settings.include_words or subtitles)
        result = TranscriptionService(job).transcribe(source)
        write_output(result, *outputs, json_words=settings.include_words)
        return 0
    except (TranscriberError, ValueError, OSError) as exc:
        logging.error("%s", exc)
        return 1
    except KeyboardInterrupt:
        return 130
