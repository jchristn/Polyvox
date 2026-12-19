# Changelog

## 1.1.0 — Word times, channels, and subtitles

All additions are opt-in. Default requests return the same output as 1.0.0.

- `include_words` adds each word's `text`, `start`, and `end` to JSON, JSONL, and SSE segments.
- `per_channel` transcribes each audio channel separately, identifies the channel on every
  segment, and merges all channels in time order without losing simultaneous speech.
  `MAX_CHANNELS` (default 2) caps the count; combined channel duration counts against
  `MAX_DURATION`. The default models are loaded once and shared between channels.
- `srt` and `vtt` output formats, with cues split on word times and speaker or channel labels.
  They are sent only after the job succeeds, so failures are HTTP errors.
- The same options in the Python library (`subtitles()`, `ChannelEngine`, `format_srt`,
  `format_vtt`), the CLI (`--include-words`, `--per-channel`, `--output-srt`, `--output-vtt`),
  and the HTTP API. `INCLUDE_WORDS` and `PER_CHANNEL` set server defaults.
- The CLI no longer requires `--output-json` and `--output-txt` when writing subtitles.
- Custom providers work unchanged. Recognizers may add `committed_until`, and either provider
  may add `fork()`, to make per-channel jobs faster to deliver and lighter on memory.
- The message for an unknown `format` now lists `srt` and `vtt`.
- `build-all.sh` / `build-all.bat` publish every public image; `DOCKERHUB_README.md` holds the
  Docker Hub overview.

Not included: custom vocabulary. NeMo-Speech.cpp v0.3.0 accepts boosted phrases, but the pinned
default model ignores them because its file has no embedded tokenizer. Four synthetic recordings
of names and product terms, and one control, gave identical transcripts with no phrases and with
boosts of 0, 1, 3, 5, and 20; the runtime logged that boosting was disabled. `nemotron-en` behaved
the same. A newer upstream conversion (revision `ea30d66deb`) does respond: at boost 3 it corrected
"Savon Kavalic" to "Siobhan Kowalczyk". It also inserted phrases nobody said, including into the
control recording, and changed one transcript even without phrases, so adopting it needs its own
evaluation.

## 1.0.0 — Initial release

- Shared stateful PCM engine with independently replaceable ASR and diarization providers.
- Nemotron streaming speech recognition and optional online speaker diarization.
- Text streaming, complete JSON, and append-only JSONL/SSE with final speaker labels.
- Per-request diarization and optional base64 WAV clips in structured segments.
- Public Python file/event APIs and live PCM sessions; HTTP client example.
- Isolated workers, bounded queues and output, deadlines, cancellation, circuit recovery,
  and retries before the first published segment.
- Timestamped request/response logs and warning-level exception tracebacks, including streaming failures.
- Polyvox HTTP server identity and concise access logs for expected HTTP client errors.
- Python 3.12–3.14, Linux amd64/arm64 containers, and configurable native accelerators.
- Checksum-pinned runtime/models, OpenAPI, Postman, automated tests, and CI/release workflows.
- Server publishing helpers use Docker Build Cloud for amd64/arm64 images tagged with a supplied version and latest.
- CPU and CUDA images include all runtime dependencies and both checksum-verified default models; no host model mount is required.
