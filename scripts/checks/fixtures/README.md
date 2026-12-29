# Check fixtures

## `stt_sample_en.wav`

Used by `scripts/checks/stt.sh` / `scripts/lib/check_stt.py` to verify
`POST /v1/audio/transcriptions` returns accurate segments and word timings.

- Spoken text: "Hello, this is a multimodal verification check."
- Synthesized **once** on this host with the rig's own `qwen3-tts` model
  (same sentence as the TTS probe in `check_multimodal.py`), so the check
  asserts known content without a runtime TTS dependency.
- Regenerate with the gateway up and `SERVER_API_KEY` exported:

```bash
curl -s -X POST http://127.0.0.1:8080/v1/audio/speech \
  -H "Authorization: Bearer $SERVER_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model": "qwen3-tts", "input": "Hello, this is a multimodal verification check.", "response_format": "wav"}' \
  -o scripts/checks/fixtures/stt_sample_en.wav
```

faster-whisper resamples internally, so the native TTS sample rate is fine.
