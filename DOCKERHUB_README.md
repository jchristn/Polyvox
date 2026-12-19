![polyvox](https://raw.githubusercontent.com/jchristn/Polyvox/main/assets/logo-dark.png)

# polyvox server

A self-hosted speech-to-text HTTP service. Send one audio or video file and get a transcript
back as text, JSON, JSONL, SSE, SRT, or WebVTT. Nothing is kept between jobs.

[GitHub](https://github.com/jchristn/Polyvox) |
[REST API](https://github.com/jchristn/Polyvox/blob/main/REST_API.md) |
[Docker guide](https://github.com/jchristn/Polyvox/blob/main/GETTING_STARTED.md) |
[Changelog](https://github.com/jchristn/Polyvox/blob/main/CHANGELOG.md)

## Quick start

```bash
docker run --rm -p 127.0.0.1:8000:8000 jchristn77/polyvox-server:v1.1.0

curl http://localhost:8000/ready
curl -F 'file=@recording.wav' 'http://localhost:8000/transcribe?format=json&diarization=true'
```

The speech-recognition and speaker-labeling models are inside the image. It needs no model
downloads, volumes, tokens, or internet access at run time.

## Tags

| Tag | Contents |
| --- | --- |
| `v1.1.0` | Word times, per-channel transcription, SRT and WebVTT output |
| `latest` | The most recent release, currently `v1.1.0` |

Each tag supports `linux/amd64` and `linux/arm64/v8`. Pin a version tag in production.
These images run on the CPU. An NVIDIA image can be built from the repository.

## Request options

Send these as query parameters or multipart fields on `POST /transcribe`:

| Option | Default | Effect |
| --- | --- | --- |
| `format` | `text` | `text`, `json`, `jsonl`, `sse`, `srt`, or `vtt` |
| `diarization` | `false` | Label speakers |
| `include_words` | `false` | Add word start and end times (JSON, JSONL, SSE) |
| `per_channel` | `false` | Transcribe each audio channel separately, for call recordings |
| `include_audio` | `false` | Add a WAV clip to each segment (JSON, JSONL, SSE) |

`text`, `jsonl`, and `sse` stream results as they are ready. Check for the final `complete`
event, or `# complete` in text: a stream that ends without it is incomplete. JSON, SRT, and
WebVTT arrive only when the whole job has succeeded.

## Configuration

| Variable | Default | Purpose |
| --- | --- | --- |
| `API_TOKEN` | none | Require `Authorization: Bearer <token>` |
| `LANGUAGE` | `auto` | Recognition language, such as `en-US` |
| `MAX_DURATION` | `7200` | Seconds of audio per job, all channels combined |
| `MAX_CHANNELS` | `2` | Channel limit for `per_channel` (up to 8) |
| `MAX_UPLOAD_BYTES` | `536870912` | Upload size limit |
| `JOB_TIMEOUT` | `3600` | Seconds allowed per job |
| `MAX_PENDING` | `0` | Jobs that may wait while one runs |

`DIARIZATION`, `INCLUDE_WORDS`, `PER_CHANNEL`, and `INCLUDE_AUDIO` change the request defaults.

The server listens on port 8000 and runs one job at a time as a non-root user (uid 10001).
Set `API_TOKEN` and use a TLS reverse proxy before exposing it beyond localhost.

## Models

- [Nemotron 3.5 ASR Streaming 0.6B](https://huggingface.co/nvidia/nemotron-3.5-asr-streaming-0.6b)
- [Nemotron 3 Diarization](https://huggingface.co/nvidia/Nemotron-3-Diarization), up to eight speakers

Speaker labels are estimates within one file, not identities. Review the model licenses for
your use.
