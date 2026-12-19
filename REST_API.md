# REST API — v1.1.0

The machine-readable contract is [openapi.yaml](openapi.yaml). Start with
`API_MODE=true uv run --no-sync polyvox`. Native default address:
`http://127.0.0.1:8000`. Docker exposes port 8000. Set `API_TOKEN` to require
`Authorization: Bearer <token>` on protected endpoints; liveness/readiness are public.

## Endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| GET / HEAD | `/` | Liveness; no model initialization |
| GET | `/ready` | Local prerequisites and circuit state; not an inference benchmark |
| GET | `/metrics` | Job/circuit counters and configured device |
| POST | `/transcribe` | Multipart upload and chosen transcript format |
| POST | `/clear-models` | Confirm idle model release; 503 if a job is active |

Every job owns its model processes; models are released on job exit.

## Request options

Upload the required multipart field `file`. Options may appear in the query
string **or** multipart body. Repeating an option, including across both
locations, returns 400. JSON request bodies are not accepted for file uploads.

| Option | Values | Default |
| --- | --- | --- |
| `format` | `text`, `json`, `jsonl`, `sse`, `srt`, `vtt` | `text` |
| `diarization` | boolean | server `DIARIZATION` (false) |
| `include_audio` | boolean | server `INCLUDE_AUDIO` (false) |
| `include_words` | boolean | server `INCLUDE_WORDS` (false) |
| `per_channel` | boolean | server `PER_CHANNEL` (false) |

Booleans accept true/false, 1/0, yes/no, case-insensitively. Invalid values return
400. Audio and word times are available only in JSON/JSONL/SSE; enabling either
with `text`, `srt`, or `vtt` returns 400. A server default counts as enabled, so
send an explicit `false` to use those formats on such a server. Options apply to that request without changing server defaults.

```bash
curl -N -F 'file=@recording.wav' \
  'http://localhost:8000/transcribe?format=sse&diarization=true&include_audio=true'

curl -F 'file=@recording.wav' -F 'format=json' -F 'diarization=false' \
  -F 'include_audio=true' http://localhost:8000/transcribe
```

Uploaded local media is decoded once to mono 16 kHz PCM, then fed to resident
ASR and optional online diarization together. HTTP upload/decode completes
before inference; live microphone PCM input is available through the Python
[Engine](LIBRARY.md). There is no WebSocket or resumable upload endpoint.

## Segments and audio

Every final segment has `start`, `end`, `len` in seconds (`len = end - start`),
`text`, and `speaker`. With diarization disabled or no confident overlapping
speaker turn, the label is `UNKNOWN`. Enabled labels such as `SPEAKER_00` are
session-local estimates, not identities. A speaker change can split an utterance.
Overlapping speech is assigned to the greatest word/turn overlap; this does not
produce separate transcripts or separate audio channels for simultaneous voices.

When `include_audio=true`, each segment additionally contains:

```json
{
  "audio": {
    "encoding": "base64",
    "content_type": "audio/wav",
    "sample_rate": 16000,
    "channels": 1,
    "data": "<base64-encoded WAV bytes>"
  }
}
```

`data` above is an illustrative placeholder. The real value decodes to a complete
PCM16 WAV for `[start, end)`, cropped from the normalized mixed recording. When
disabled, `audio` is absent. Output base64 audio is capped across the job by
`MAX_AUDIO_BYTES` (64 MiB default); reaching the cap fails the job. Base64 adds
approximately one third to binary size. Large clips also affect proxy/client
buffer limits.

### Word times

With `include_words=true`, each segment also contains its words in spoken order.
Times are seconds on the same clock as the segment and stay within it:

```json
{
  "start": 0.96, "end": 1.6, "len": 0.64, "text": "And so", "speaker": "UNKNOWN",
  "words": [
    {"text": "And", "start": 0.96, "end": 1.2},
    {"text": "so", "start": 1.28, "end": 1.6}
  ]
}
```

The segment `text` is the words joined by spaces. Precision follows the model;
the default recognizer reports times in 80 ms steps. `words` is absent unless
requested, and metadata then also contains `include_words: true`.

## Per-channel transcription

By default all channels are mixed to mono, which can lose words when people talk
at once. With `per_channel=true`, each channel of the first audio stream is
transcribed separately on one shared clock:

```json
{"channel": 0, "start": 4.08, "end": 4.72, "len": 0.64, "text": "ask not", "speaker": "UNKNOWN"}
{"channel": 1, "start": 4.24, "end": 8.0, "len": 3.76, "text": "The weather was pleasant", "speaker": "UNKNOWN"}
```

- Every segment has a zero-based `channel`, in the source file's channel order.
- Segments from all channels arrive in `start` order. Speech at the same time on
  two channels stays in two segments whose times overlap.
- A segment is held until no other channel can still produce an earlier one. With
  the default recognizer a silent channel adds at most about `SEGMENT_SECONDS` of audio.
- Metadata adds `per_channel`, `channels`, and `channel_languages` (one entry per
  channel). The top-level `language` is the first channel's detected language.

| Combined with | Behavior |
| --- | --- |
| `diarization` | Runs separately in each channel. Labels are local to a channel: `SPEAKER_00` on channel 0 and on channel 1 are different people. Identify a speaker by `channel` and `speaker` together. Not needed when each channel has one speaker. |
| `include_audio` | Each clip contains only its segment's channel. `MAX_AUDIO_BYTES` covers all channels together. |
| `include_words` | Word times use the shared clock. |
| Mono input | Succeeds with one channel, numbered 0. |
| `text`, `srt`, `vtt` | Each line or cue names its channel, for example `CH1`. |

Every channel is inference work. `MAX_DURATION` therefore limits duration
multiplied by channels: at the default 7200 s, a stereo file can run one hour.
`JOB_TIMEOUT` covers all channels together, and channels run one after another, so
expect roughly the processing time of one mono file per channel. The default
models are loaded once and shared, so extra channels need little more memory.
Files with more than `MAX_CHANNELS` channels (default 2, at most 8) return 422;
channels are never dropped silently. Recordings that store speakers as separate
audio *streams* rather than channels are not supported; only the first is read.

## SRT and VTT

`application/x-subrip; charset=utf-8` and `text/vtt; charset=utf-8`:

```text
1
00:00:00,960 --> 00:00:02,560
SPEAKER_00: And so my fellow Americans

```

Neither format can mark a file as complete, so the service finishes the job before
sending anything. HTTP 200 means the file is whole; any failure is a JSON error
with the statuses below. These formats are not incremental.

- Long segments are split at word boundaries using word times. Cues have at most
  two lines of 42 characters and cover at most 7 seconds of speech. A single word
  longer than a line is not broken.
- Cues start exactly when their first word starts. Very short cues stay up for one
  second, or until the same channel's next cue.
- Speaker labels appear on every cue when diarization is on, channel labels when
  `per_channel` is on (`CH0 SPEAKER_00: ...`). Cues from different channels can overlap.
- VTT escapes `&`, `<`, and `>`. SRT has no escape syntax, so an invisible
  zero-width space stops players from reading speech as markup or timing.
- A file without speech produces an empty SRT body or a VTT with only its header.

## Text stream

`Content-Type: text/plain; charset=utf-8`. Each segment is a complete line:

```text
[0.0-1.2 SPEAKER_00] Hello there.
[1.5-2.1 SPEAKER_01] Welcome.
# complete
```

Blank lines are heartbeats. Require the final `# complete` line. On failure,
`# error {"type":"error",...}` replaces completion. A closed connection without
a terminal marker means incomplete output. Text is diarized when enabled, and
has `UNKNOWN` labels otherwise. With `per_channel` the label starts with the
channel: `[0.0-1.2 CH0 SPEAKER_00] Hello there.` CLI text files contain transcript
lines only.

## Full JSON

`Content-Type: application/json`. The response is returned after both models
finish. This abbreviated example omits optional audio and some metadata:

```json
{
  "segments": [
    {"start": 0.0, "end": 1.2, "len": 1.2, "text": "Hello there.", "speaker": "SPEAKER_00"}
  ],
  "segment_count": 1,
  "language": "en-US",
  "metadata": {
    "backend": "streaming-engine",
    "asr_provider": "nemo",
    "diarization_provider": "nemo",
    "device": "cpu",
    "diarization_device": "cpu",
    "diarization": true,
    "include_audio": false,
    "alignment": "word-timestamps",
    "single_pass": true
  }
}
```

Metadata also includes configured model paths, requested ASR device, and attempts.
Disabled diarization has null provider/model/device metadata. Complete JSON
buffers all segments; choose an event stream for incremental consumption.

## JSONL and SSE

JSONL uses `application/x-ndjson`: one compact JSON event per line. SSE uses
`text/event-stream`: `event: <type>` and `data: <JSON>` followed by a blank line.
Both transports carry the same records. Every record contains `request_id`.
This illustrative JSONL sequence abbreviates completion metadata:

```jsonl
{"type":"started","request_id":"r1"}
{"type":"attempt","request_id":"r1","attempt":1,"reset":true,"requested_device":"cpu","device":"cpu"}
{"type":"segment","request_id":"r1","attempt":1,"id":0,"final":true,"segment":{"start":0.0,"end":1.2,"len":1.2,"text":"Hello there.","speaker":"SPEAKER_00"}}
{"type":"segment","request_id":"r1","attempt":1,"id":1,"final":true,"segment":{"start":1.5,"end":2.1,"len":0.6,"text":"Welcome.","speaker":"SPEAKER_01"}}
{"type":"complete","request_id":"r1","segment_count":2,"language":"en-US","metadata":{"single_pass":true}}
```

An SSE segment is framed as:

```text
event: segment
data: {"type":"segment","request_id":"r1","attempt":1,"id":0,"final":true,"segment":{"start":0.0,"end":1.2,"len":1.2,"text":"Hello there.","speaker":"SPEAKER_00"}}

```

Segments are append-only, with contiguous zero-based IDs and `final: true`.
Text and speaker labels arrive together. There are no provisional segments or
later diarization updates. With audio enabled, the same event's `segment`
contains the `audio` object. With diarization disabled, words can be released
without waiting for the diarizer watermark.

`heartbeat` events arrive during idle waits (nominally every five seconds).
`attempt` may repeat only before the first segment; `reset` therefore never
discards published transcript content. Once any segment has been published,
backend failure ends the stream with `error`; the service does not replay audio
or duplicate segments through an automatic retry. `complete` is the only success
signal; compare `segment_count` with received segments. An error record contains
`error`, `status`, optional `detail`, and sometimes `retry_after`. Unexpected
connection closure is not success. SSE has no resumable event IDs/Last-Event-ID.

Use POST `fetch` and a streaming UTF-8 decoder in browsers; `EventSource` cannot
send multipart POST. Network chunks are not event boundaries. Disable proxy
response buffering and use suitable idle/request timeouts. See the maintained
[Python streaming client](examples/README.md) and [Postman checks](postman/README.md).

## Service logs

The production server sends `Server: Polyvox` on HTTP responses, including
errors generated by Waitress before a request reaches the application.

The server writes timestamped logs to stderr, including one request and one
response entry for every request reaching the application:

```text
2026-11-15 08:37:36,139 INFO waitress Request received from 127.0.0.1: POST http://localhost:8000/transcribe?format=sse 48844 bytes
2026-11-15 08:37:36,140 INFO waitress Response sent for 127.0.0.1: POST http://localhost:8000/transcribe?format=sse 200
2026-11-15 08:37:36,141 WARN waitress Exception encountered:
Traceback (most recent call last):
  ...
polyvox.errors.BackendFailure: Backend unavailable
```

The IP is the connection peer; untrusted forwarding headers do not override it.
The URL includes the query string. Bytes are the declared request body length,
including multipart overhead, not just the audio file size. An explicit zero
length reports zero. EOF-terminated inputs without a declared length report
`unknown` (including bodyless requests when Waitress omits the length).
Logging does not read or buffer the request body.

The response entry records the HTTP status when response headers are prepared.
For streaming output, it precedes completion; a 200 entry does not mean inference
succeeded. Read the terminal event/marker to determine success. Expected client
errors such as 400, 404, and 405 keep their access logs without exception
tracebacks. Unknown routes return JSON 404 responses; Polyvox does not implement
`/api/v1/ws`, authentication refresh, or notification/messaging endpoints.
Clients requesting these paths should use the URL of their intended service.
Server exceptions, including streaming failures and backend failures being retried, log full
tracebacks and chained causes at `WARN`. Tracebacks stay in server logs; API error
responses retain their existing sanitization. Requests rejected by Waitress before
reaching the application use Waitress's own diagnostics.

## Errors, safeguards, and limits

Option, authentication, upload, and prerequisite errors before streaming use
normal HTTP JSON errors. For full JSON, SRT, and VTT, processing errors also use
HTTP statuses.
For text/JSONL/SSE, HTTP 200 can be followed by a terminal error because headers
have already been sent. Always consume the terminal record/marker.

| Status | Examples |
| --- | --- |
| 400 | Missing file, invalid/repeated option, audio or word times with text/srt/vtt |
| 401 | Missing or invalid configured bearer token |
| 413 | Upload exceeds `MAX_UPLOAD_BYTES` |
| 422 | Invalid/unsupported media; duration, channel-count, or audio-output limit |
| 503 | Capacity, circuit cooldown, unavailable/misconfigured backend |
| 504 | Processing deadline exceeded |

Defaults: upload 512 MiB, duration 7200 s (all channels combined), two channels, job deadline 3600 s, no pending jobs,
queue wait 5 s, one retry, CPU fallback disabled, circuit opens after three
backend failures for 30 s. `MAX_PENDING` allows a bounded queue; one inference
job runs at a time per service. Streaming buffers at most 16 events and applies
backpressure. Disconnect detection cancels workers and removes temporary files;
proxies can delay detection. Jobs are not persisted across server/host failure.
Set external disk/memory limits and supervise the service.

Model/device selection is server configuration, not request-supplied code.
`MODEL_PATH`, `DIARIZATION_MODEL`, `ASR_PROVIDER`, `DIARIZATION_PROVIDER`,
`NEMO_RUNTIME_DIR`, `DEVICE`, `DIARIZATION_DEVICE`, `GPU_DEVICE`, and `LANGUAGE`
select providers. `SEGMENT_SECONDS` (default 8; range 1–30) bounds ASR endpoint
intervals; shorter intervals can reduce recognition context. The diarization
watermark uses `DIARIZATION_HOLDBACK` (default and native minimum 1.2 s). `CPU_FALLBACK=true` permits
eligible ASR retries on CPU and reports the actual device; it does not convert
a GPU-only diarizer. See `polyvox/config.py` for all validated settings.
