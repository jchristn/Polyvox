"""Small HTTP adapter; resource and recovery policy lives in the service."""

import hmac
import logging
import os
import tempfile
import threading
import uuid
from pathlib import Path

from flask import Flask, Response, g, jsonify, request
from werkzeug.exceptions import HTTPException

from .config import Settings, boolean
from .errors import BackendFailure, Busy, ConfigurationError, TranscriberError
from .output import STREAM_FORMATS, SUBTITLES, validate_output
from .service import TranscriptionService
from .streaming import stream_response

logger = logging.getLogger("waitress")
SUBTITLE_TYPES = {"srt": "application/x-subrip; charset=utf-8", "vtt": "text/vtt; charset=utf-8"}


def create_app(settings: Settings | None = None, service=None) -> Flask:
    settings = settings or Settings.from_env()
    service = service or TranscriptionService(settings)
    app = Flask(__name__)
    app.json.sort_keys = False
    app.config.update(
        MAX_CONTENT_LENGTH=settings.max_upload_bytes,
        MAX_FORM_MEMORY_SIZE=512 * 1024,
        MAX_FORM_PARTS=8,
    )
    app.extensions["transcription_service"] = service
    uploads = threading.BoundedSemaphore(1 + settings.max_pending)
    token = os.environ.get("API_TOKEN", "")

    @app.before_request
    def authenticate():
        g.request_id = uuid.uuid4().hex
        size = request.content_length
        if size is None:
            size = "unknown" if request.environ.get("wsgi.input_terminated") else 0
        logger.info(
            "Request received from %s: %s %s %s bytes",
            request.remote_addr,
            request.method,
            request.url,
            size,
        )
        if (
            token
            and request.path not in ("/", "/ready")
            and not hmac.compare_digest(
                request.headers.get("Authorization", "").encode(), f"Bearer {token}".encode()
            )
        ):
            return jsonify(error="unauthorized", request_id=g.request_id), 401
        return None

    @app.after_request
    def response_headers(response):
        response.headers["X-Request-ID"] = g.request_id
        response.headers["Cache-Control"] = "no-store"
        logger.info(
            "Response sent for %s: %s %s %s",
            request.remote_addr,
            request.method,
            request.url,
            response.status_code,
        )
        return response

    @app.errorhandler(TranscriberError)
    def service_error(exc):
        logger.warning("Exception encountered:", exc_info=True)
        detail = str(exc)
        if isinstance(exc, (BackendFailure, ConfigurationError)):
            detail = "Backend unavailable; inspect service logs and configuration"
        response = jsonify(error=exc.code, detail=detail, request_id=g.request_id)
        response.status_code = exc.status
        if exc.status == 503:
            response.headers["Retry-After"] = str(max(1, int(settings.cooldown)))
        return response

    @app.errorhandler(HTTPException)
    def http_error(exc):
        if exc.code is None or exc.code >= 500:
            logger.warning("Exception encountered:", exc_info=True)
        return jsonify(error=exc.name, request_id=g.request_id), exc.code

    @app.errorhandler(Exception)
    def unexpected_error(exc):
        logger.warning("Exception encountered:", exc_info=True)
        return jsonify(error="internal_error", request_id=g.request_id), 500

    @app.get("/")
    def health():
        return jsonify(status="ok")

    @app.get("/ready")
    def ready():
        service.check_ready()
        return jsonify(status="ready", scope="configuration-and-circuit")

    @app.get("/metrics")
    def metrics():
        return jsonify(service.snapshot())

    @app.post("/clear-models")
    def clear_models():
        service.clear_models()
        return jsonify(status="ok", message="No cached models; each job releases its models")

    @app.post("/transcribe")
    def transcribe():
        if not uploads.acquire(blocking=False):
            raise Busy("Upload capacity reached; retry later")
        temp = None
        handed_off = False
        cleaned = False

        def cleanup():
            nonlocal cleaned
            if not cleaned:
                cleaned = True
                try:
                    if temp is not None:
                        temp.cleanup()
                finally:
                    uploads.release()

        try:

            def option(name, default):
                values = request.args.getlist(name) + request.form.getlist(name)
                if len(values) > 1:
                    raise ValueError(f"Specify {name} once, in query or multipart body")
                return values[0] if values else default

            try:
                output_format = option("format", "text")
                options = {
                    name: boolean(option(name, str(getattr(settings, name))))
                    for name in ("diarization", "include_audio", "include_words", "per_channel")
                }
                validate_output(output_format, service.options(**options))
            except (ValueError, ConfigurationError) as exc:
                return jsonify(error=str(exc)), 400
            file = request.files.get("file")
            if file is None or not file.filename:
                return jsonify(error="Provide a file in the multipart 'file' field"), 400
            service.check_ready(service.options(**options))
            temp = tempfile.TemporaryDirectory(prefix="polyvox-upload-", dir=settings.temp_dir)
            # Never use the client filename as a path or argument.
            source = Path(temp.name) / "upload"
            file.save(source)
            if not source.stat().st_size:
                return jsonify(error="File is empty"), 400
            if output_format in STREAM_FORMATS:
                response = stream_response(
                    service, source, cleanup, g.request_id, output_format, **options
                )
                handed_off = True
                return response
            if output_format in SUBTITLES:
                # Subtitles cannot carry a completion marker. Finish before sending any
                # headers so every failure keeps its HTTP error status.
                return Response(
                    service.subtitles(source, output_format, **options),
                    content_type=SUBTITLE_TYPES[output_format],
                )
            return jsonify(service.transcribe(source, **options))
        finally:
            if not handed_off:
                cleanup()

    return app
