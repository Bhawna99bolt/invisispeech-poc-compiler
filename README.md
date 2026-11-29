# InvisiSpeech PoC Compiler

**Author:** Bhawna Ahirwar  
**License:** MIT

A single-file, standard-library-only software companion prototype. It accepts an
already-decoded silent-speech transcript plus optional BLE/VPU packet metadata
and emits deterministic JSON Intent IR for a host device or private feedback
module.

**This does not implement BLE, ADPCM decoding, Whisper, or the InvisiSpeech
hardware.** It is an adapter after the existing receiver/decoder output. The
included packet frames are metadata simulations, not real VPU audio.

## Run in one command

Requires Python 3.8+; no `pip install`:

```bash
python invisispeech_poc_compiler.py --demo
```

The demo runs five fixed cases:

1. Clean Smart Home command: `Turn on the lights` in `quiet_library`.
2. Noisy playback command: `skp frwrd thirt secnds` in `noisy_public`,
   with simulated ambient noise metadata of 70 dB.
3. Knowledge query: `What is the latest quarterly revenue of Apple?` in
   `privacy_meeting`.
4. Slot extraction: `Text Mom by location` in `privacy_meeting`, extracting
   `contact="Mom"` and `context="location"`.
5. Degraded navigation transcript: `get directn to hm` in `walking_motion`.
   The corrected destination is `home`; confidence is below the walking
   threshold, so the result requires a private haptic confirmation.

Each case prints a complete `invisispeech.intent_ir.v1` JSON object.

Compile a transcript directly:

```bash
python invisispeech_poc_compiler.py --text "Turn on the lights" \
  --env quiet_library --device private_feedback_module
```

Or pipe text from another process:

```bash
echo "skp frwrd thirt secnds" | \
  python invisispeech_poc_compiler.py --env noisy_public
```

Show compiler metadata:

```bash
python invisispeech_poc_compiler.py --version
```

## Supported intents and slots

The closed-set intent map covers the Appendix A.1 task examples:

| Task family | Example utterance | Intent | Extracted slots |
|---|---|---|---|
| Smart Home | `Turn on the lights` | `smart_home_on` | — |
| Smart Home | `Turn off the TV` | `smart_home_off` | — |
| Smart Home | `Arm the security system` | `arm_security_system` | — |
| Music & Podcasts | `Skip forward 30 seconds` | `skip_forward` | `duration=30`, `unit="seconds"` |
| Music & Podcasts | `Pause the TV` | `pause_media` | — |
| Calls & Texts | `Text Mom by location` | `send_message` | `contact="Mom"`, `context="location"` |
| Calls & Texts | `Answer the phone` | `answer_call` | — |
| Knowledge & Answers | `What is the latest quarterly revenue of Apple?` | `knowledge_query` | `entity="Apple"`, normalized `query` |
| Navigation & Maps | `Get direction to home` | `navigate` | `destination="home"` |

Explicit phonetic aliases normalize the supplied degraded examples:
`skp frwrd thirt secnds` becomes `skip forward thirty seconds`, and
`get directn to hm` becomes `get direction to home`. A small token-level
`difflib` fallback remains available for other near-matches. This is
deterministic rule-based normalization, not acoustic recognition.

## Environment-aware confidence and feedback

The compiler applies a minimum confidence threshold by environment:

| Environment | Confidence threshold |
|---|---:|
| `quiet_library` | 0.65 |
| `noisy_public` | 0.70 |
| `privacy_meeting` | 0.75 |
| `walking_motion` | 0.85 |

If a recognized intent falls below the active environment threshold, the IR
status is `needs_haptic_confirmation` and the private feedback cue uses
`confirm_tap_haptic`. The cue sets `auto_execution_allowed` to `false`; the
compiler does not dispatch or execute commands.

The `walking_motion` mode represents a stricter operating context for motion
degradation. The paper's Table 2 reports 91.54% accuracy while sitting versus
47.63% while walking. The accompanying motivation is motion-induced VPU
artifacts, including footstep and body vibration. The higher 0.85 threshold is
a conservative prototype policy motivated by that reported performance gap;
it is not a measured or validated threshold from the paper.

## Example Output (`invisispeech.intent_ir.v1`)

Representative complete JSON from demo case 5 (`get directn to hm`). The
`compiler_ms` value is runtime-dependent and will vary between runs.

```json
{
  "confidence": 0.82,
  "confidence_threshold": 0.85,
  "environment_mode": "walking_motion",
  "intent": "navigate",
  "latency": {
    "compiler_budget_ms": 200.0,
    "compiler_ms": 0.376,
    "compiler_within_budget": true,
    "end_to_end_measured": true,
    "note": "Compiler timing excludes BLE transport and Whisper/decoder latency.",
    "receiver_reported_ms": 18.0
  },
  "private_feedback_cue": {
    "auto_execution_allowed": false,
    "channel": "private_haptic",
    "confirmation_required": true,
    "display": "none",
    "intensity": "low",
    "pattern": "confirm_tap_haptic",
    "reason": "below_environment_confidence_threshold",
    "speech": "disabled"
  },
  "schema": "invisispeech.intent_ir.v1",
  "slots": {
    "destination": "home"
  },
  "source": {
    "ambient_noise_db": null,
    "codec": "ADPCM",
    "matched_command_phrase": "get direction to",
    "mcu": "NINA-B306",
    "normalized_transcript": "get direction to home",
    "raw_transcript": "get directn to hm",
    "sample_rate_hz": 8000,
    "transport": "BLE",
    "vpu_frame_count": 2
  },
  "status": "needs_haptic_confirmation",
  "target_device": "private_feedback_module"
}
```

## Hook into an existing Whisper/BLE receiver

Call `compile_intent()` after the receiver has assembled packet metadata and
the Whisper/residual-mapper stage has produced text:

```python
import json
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

# Apply application authorization and confirmation policy before dispatch.
payload = json.dumps(intent_ir)
```

`packet_meta` may be omitted if the receiver only exposes text. Each frame may
include `seq`, `timestamp_ms`, and `payload_bytes`. The compiler reports its
own processing time and, when both host timestamps are supplied, the
receiver-reported interval. Optional `ambient_noise_db` metadata is passed
through to the source section of the IR.

Supported environment modes: `quiet_library`, `noisy_public`,
`privacy_meeting`, `walking_motion`. Supported targets: `smartphone`,
`ar_glasses`, `private_feedback_module`.

## What it demonstrates

- Rule-based intent mapping with conservative `difflib` fuzzy matching and an
  explicit phonetic/typo alias table.
- Slot extraction for message contacts/context, skip-forward durations,
  contacts, timer durations, navigation destinations, knowledge-query entities,
  and app names.
- Context-aware private feedback routing. Public speech is disabled.
- Environment-specific confidence thresholds and a haptic confirmation state
  that explicitly blocks automatic execution when confidence is too low.
- A versioned `invisispeech.intent_ir.v1` JSON shape with confidence and
  clarification states.

## Scope and research caveats

The ~200 ms figure is a **compiler-side target**, not a claim that the whole
BLE → Whisper → Intent IR path meets 200 ms. BLE and decoder timings are
reported only when the receiver supplies timestamps. The rule set is
intentionally small and cannot solve open-vocabulary recognition generally.
Fuzzy matching can produce false positives; use confidence thresholds,
confirmation, allowlists, and application-specific authorization before
executing consequential actions. The demo's contact/destination values are
illustrative text slots, not verified entities.

The reported sitting/walking accuracy figures are paper-reported results, not
measurements produced by this software prototype. The demo's packet metadata,
noise level, confidence values, and feedback decisions are simulated.

---

Author: Bhawna Ahirwar | License: MIT
