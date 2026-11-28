# InvisiSpeech PoC Compiler

A single-file, standard-library-only software companion prototype. It accepts an already-decoded silent-speech transcript plus optional BLE/VPU packet metadata and emits deterministic JSON Intent IR for a host device or private feedback module.

**This does not implement BLE, ADPCM decoding, Whisper, or the InvisiSpeech hardware.** It is an adapter after the existing receiver/decoder output. The included packet frames are metadata simulations, not real VPU audio.

## Run in one command

Requires Python 3.8+; no `pip install`:

```bash
python invisispeech_poc_compiler.py --demo
```

The demo runs five fixed cases: a clean volume command, noisy/partial playback text, a fuzzy contact name, a partial timer command, and a noisy navigation command. Each prints an Intent IR JSON object and latency fields.

Compile a transcript directly:

```bash
python invisispeech_poc_compiler.py --text "turn the volume up" --env quiet_library --device smartphone
```

Or pipe text from another process:

```bash
echo "paly nex trak" | python invisispeech_poc_compiler.py --env noisy_public
```

Supported environment modes: `quiet_library`, `noisy_public`, `privacy_meeting`. Supported targets: `smartphone`, `ar_glasses`, `private_feedback_module`.

## Hook into an existing Whisper/BLE receiver

Call `compile_intent()` after the receiver has assembled packet metadata and the Whisper/residual-mapper stage has produced text:

```python
from invisispeech_poc_compiler import compile_intent

intent_ir = compile_intent(
    raw_text=whisper_transcript,
    packet_meta={
        "transport": "BLE",
        "mcu": "NINA-B306",
        "codec": "ADPCM",
        "sample_rate_hz": 8000,
        "capture_started_ms": capture_start_ms,
        "host_received_ms": host_receive_ms,
        "frames": vpu_frame_metadata,
    },
    environment="privacy_meeting",
    target_device="ar_glasses",
)
# Serialize or dispatch only after applying your application's safety policy:
payload = json.dumps(intent_ir)
```

`packet_meta` may be omitted if the receiver only exposes text. Each frame may include `seq`, `timestamp_ms`, and `payload_bytes`. The compiler reports its own processing time and, when both host timestamps are supplied, the receiver-reported interval.

## What it demonstrates

- Rule-based intent mapping with conservative `difflib` fuzzy matching and a small explicit typo/phonetic alias table.
- Slot extraction for contacts, timer durations, navigation destinations, and app names.
- Context-aware private feedback routing: low-intensity haptic patterns for library/public contexts and a discreet AR HUD micro-prompt for privacy meetings; public speech is disabled.
- A versioned `invisispeech.intent_ir.v1` JSON shape with confidence and clarification states.

## Scope and research caveats

The ~200 ms figure is a **compiler-side target**, not a claim that the whole BLE → Whisper → Intent IR path meets 200 ms. BLE and decoder timings are reported only when the receiver supplies timestamps. The rule set is intentionally small and cannot solve open-vocabulary recognition generally. Fuzzy matching can produce false positives; use confidence thresholds, confirmation, allowlists, and application-specific authorization before executing consequential actions. The demo's contact/destination values are illustrative text slots, not verified entities.
