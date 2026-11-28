#!/usr/bin/env python3
"""
InvisiSpeech PoC Compiler
-------------------------
A dependency-free software adapter from decoded silent-speech text plus BLE/VPU
packet metadata to deterministic Intent IR JSON.

This is a research prototype, not a Whisper decoder, BLE stack, or safety-critical
command recognizer. It does not modify or emulate the InvisiSpeech hardware.
"""
import json
import re
import sys
import time
import difflib


TARGET_COMPILER_MS = 200.0

# Closed-set intent vocabulary. Add project-specific aliases/slots here.
COMMANDS = {
    "volume_up": ["volume up", "increase volume", "turn it up", "louder"],
    "volume_down": ["volume down", "decrease volume", "turn it down", "quieter"],
    "play_pause": ["play", "pause", "play pause", "toggle playback"],
    "next_track": ["next song", "next track", "skip", "skip song"],
    "previous_track": ["previous song", "previous track", "go back", "back song"],
    "call_contact": ["call", "phone"],
    "send_message": ["send message", "text", "message"],
    "set_timer": ["set timer", "timer"],
    "weather": ["weather", "forecast"],
    "navigate": ["navigate", "directions", "take me to", "route to"],
    "open_app": ["open app", "launch"],
    "unknown": [],
}

# Deterministic, deliberately small phonetic/noise normalization table.
TOKEN_ALIASES = {
    "volum": "volume", "volumne": "volume", "volum up": "volume up",
    "loder": "louder", "louderr": "louder", "paly": "play",
    "plaay": "play", "paus": "pause", "pasue": "pause",
    " nex": " next", "nxt": "next", "trak": "track", "trac": "track",
    "skp": "skip", "cal": "call", "kall": "call", "masege": "message",
    "mesage": "message", "timr": "timer", "tmer": "timer",
    "wether": "weather", "wheather": "weather", "navagate": "navigate",
    "direcsions": "directions", "direcion": "directions",
}

ENVIRONMENTS = {"quiet_library", "noisy_public", "privacy_meeting"}
DEVICES = {"smartphone", "ar_glasses", "private_feedback_module"}


def _clean(text):
    """Normalize punctuation/spacing without changing the source transcript."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9' ]+", " ", str(text).lower())).strip()


def normalize_transcript(raw_text):
    """Apply explicit aliases, then conservative token-level fuzzy correction."""
    text = _clean(raw_text)
    for wrong, right in sorted(TOKEN_ALIASES.items(), key=lambda item: -len(item[0])):
        text = re.sub(r"\b" + re.escape(wrong.strip()) + r"\b", right, text)

    vocabulary = set()
    for phrases in COMMANDS.values():
        for phrase in phrases:
            vocabulary.update(phrase.split())
    vocabulary.update({
        "call", "message", "timer", "weather", "navigate", "volume",
        "up", "down", "play", "pause", "next", "previous", "track",
        "song", "skip", "open", "app", "to", "the", "it", "for",
        "minutes", "minute", "in", "directions", "send", "set",
    })

    corrected = []
    for token in text.split():
        if token in vocabulary or len(token) < 4:
            corrected.append(token)
            continue
        match = difflib.get_close_matches(token, vocabulary, n=1, cutoff=0.78)
        corrected.append(match[0] if match else token)
    return " ".join(corrected)


def parse_vpu_packets(packet_meta):
    """
    Validate/normalize simulated receiver metadata. Payload bytes are represented
    as a count or opaque string; audio decoding remains the upstream decoder's job.
    """
    if packet_meta is None:
        packet_meta = {}
    if isinstance(packet_meta, str):
        packet_meta = json.loads(packet_meta)
    frames = packet_meta.get("frames", [])
    normalized = []
    for index, frame in enumerate(frames):
        normalized.append({
            "seq": int(frame.get("seq", index)),
            "timestamp_ms": frame.get("timestamp_ms"),
            "codec": frame.get("codec", packet_meta.get("codec", "ADPCM")),
            "sample_rate_hz": int(frame.get("sample_rate_hz",
                                             packet_meta.get("sample_rate_hz", 8000))),
            "payload_bytes": int(frame.get("payload_bytes", 0)),
        })
    return {
        "transport": packet_meta.get("transport", "BLE"),
        "mcu": packet_meta.get("mcu", "NINA-B306"),
        "codec": packet_meta.get("codec", "ADPCM"),
        "sample_rate_hz": int(packet_meta.get("sample_rate_hz", 8000)),
        "frame_count": len(normalized),
        "frames": normalized,
        "host_received_ms": packet_meta.get("host_received_ms"),
        "capture_started_ms": packet_meta.get("capture_started_ms"),
    }


def track_latency(packet_info, compile_started, compile_finished):
    """Report observable metadata and local compiler time; never invent BLE timing."""
    compiler_ms = max(0.0, (compile_finished - compile_started) * 1000.0)
    capture = packet_info.get("capture_started_ms")
    received = packet_info.get("host_received_ms")
    receiver_ms = None
    if isinstance(capture, (int, float)) and isinstance(received, (int, float)):
        receiver_ms = max(0.0, float(received) - float(capture))
    return {
        "compiler_ms": round(compiler_ms, 3),
        "receiver_reported_ms": round(receiver_ms, 3) if receiver_ms is not None else None,
        "compiler_budget_ms": TARGET_COMPILER_MS,
        "compiler_within_budget": compiler_ms <= TARGET_COMPILER_MS,
        "end_to_end_measured": receiver_ms is not None,
        "note": "Compiler timing excludes BLE transport and Whisper/decoder latency."
    }


def _extract_slots(intent, text):
    slots = {}
    if intent == "call_contact":
        match = re.search(r"\b(?:call|phone)\s+(.+)$", text)
        if match:
            slots["contact"] = match.group(1).strip()
    elif intent == "send_message":
        match = re.search(r"\b(?:to|text|message)\s+([a-z][a-z0-9 ]+)", text)
        if match:
            value = match.group(1).strip()
            value = re.sub(r"\s+(?:saying|that says|to say)\s+.*$", "", value)
            slots["recipient_or_content"] = value
    elif intent == "set_timer":
        match = re.search(r"\b(\d{1,3})\s*(seconds?|secs?|minutes?|mins?|hours?|hrs?)\b", text)
        if match:
            unit = match.group(2)
            canonical = "seconds" if unit.startswith(("sec",)) else (
                "hours" if unit.startswith(("hour", "hr")) else "minutes")
            slots.update({"duration": int(match.group(1)), "unit": canonical})
    elif intent == "navigate":
        match = re.search(r"\b(?:to|for)\s+(.+)$", text)
        if match:
            slots["destination"] = match.group(1).strip()
    elif intent == "open_app":
        match = re.search(r"\b(?:open app|launch|open)\s+(.+)$", text)
        if match:
            slots["app"] = match.group(1).strip()
    return slots


def _select_intent(normalized):
    # Prefer longest matching phrase; tie-break by stable intent name.
    candidates = []
    for intent, phrases in COMMANDS.items():
        for phrase in phrases:
            if phrase and re.search(r"\b" + re.escape(phrase) + r"\b", normalized):
                candidates.append((len(phrase.split()), len(phrase), intent, phrase))
    if candidates:
        candidates.sort(key=lambda row: (-row[0], -row[1], row[2]))
        return candidates[0][2], candidates[0][3], 0.98

    # Fuzzy whole-transcript fallback for partial/noisy utterances.
    choices = [(phrase, intent) for intent, phrases in COMMANDS.items()
               for phrase in phrases if phrase]
    best = difflib.get_close_matches(normalized, [p for p, _ in choices],
                                     n=1, cutoff=0.58)
    if best:
        phrase = best[0]
        intent = next(i for p, i in choices if p == phrase)
        score = difflib.SequenceMatcher(None, normalized, phrase).ratio()
        return intent, phrase, round(min(0.90, score), 3)
    return "unknown", None, 0.0


def route_feedback(environment, intent, confidence):
    """Choose a discreet output channel; no public speaker/screen by default."""
    mode = environment if environment in ENVIRONMENTS else "quiet_library"
    if mode == "quiet_library":
        cue = {
            "channel": "private_haptic",
            "pattern": "two_short_pulses" if confidence >= 0.70 else "one_long_pulse",
            "intensity": "low",
            "display": "none",
            "speech": "disabled",
        }
    elif mode == "noisy_public":
        cue = {
            "channel": "private_haptic",
            "pattern": "one_medium_pulse" if confidence >= 0.70 else "three_short_pulses",
            "intensity": "medium",
            "display": "none",
            "speech": "disabled",
        }
    else:  # privacy_meeting
        cue = {
            "channel": "ar_hud_micro_prompt",
            "pattern": "subtle_edge_tick",
            "intensity": "minimal",
            "display": "glanceable_private_confirmation",
            "speech": "disabled",
        }
    cue["reason"] = "low_confidence_confirmation" if confidence < 0.70 else "discreet_acknowledgement"
    return cue


def compile_intent(raw_text, packet_meta=None, environment="quiet_library",
                   target_device="smartphone"):
    """Compile decoded transcript to a stable JSON-serializable Intent IR dict."""
    started = time.perf_counter()
    packet_info = parse_vpu_packets(packet_meta)
    normalized = normalize_transcript(raw_text)
    intent, matched_phrase, confidence = _select_intent(normalized)

    # Slot extraction is intentionally rule-based and inspectable.
    slots = _extract_slots(intent, normalized)
    if intent == "unknown":
        status = "needs_clarification"
    elif intent in {"call_contact", "send_message", "set_timer", "navigate", "open_app"} and not slots:
        status = "needs_slot"
        confidence = min(confidence, 0.62)
    else:
        status = "ready"

    device = target_device if target_device in DEVICES else "smartphone"
    cue = route_feedback(environment, intent, confidence)
    finished = time.perf_counter()

    return {
        "schema": "invisispeech.intent_ir.v1",
        "intent": intent,
        "slots": slots,
        "confidence": round(confidence, 3),
        "status": status,
        "source": {
            "raw_transcript": str(raw_text),
            "normalized_transcript": normalized,
            "matched_command_phrase": matched_phrase,
            "transport": packet_info["transport"],
            "mcu": packet_info["mcu"],
            "codec": packet_info["codec"],
            "sample_rate_hz": packet_info["sample_rate_hz"],
            "vpu_frame_count": packet_info["frame_count"],
        },
        "target_device": device,
        "environment_mode": environment if environment in ENVIRONMENTS else "quiet_library",
        "private_feedback_cue": cue,
        "latency": track_latency(packet_info, started, finished),
    }


def _simulated_packets(seed):
    """Deterministic metadata only; no audio samples or hardware connection."""
    return {
        "transport": "BLE", "mcu": "NINA-B306", "codec": "ADPCM",
        "sample_rate_hz": 8000,
        "capture_started_ms": 1000 + seed * 100,
        "host_received_ms": 1018 + seed * 100,
        "frames": [
            {"seq": seed * 2, "timestamp_ms": 1000 + seed * 100, "payload_bytes": 20},
            {"seq": seed * 2 + 1, "timestamp_ms": 1010 + seed * 100, "payload_bytes": 18},
        ],
    }


def run_demo():
    cases = [
        ("Turn the volume up", "quiet_library", "smartphone"),
        ("paly nex trak", "noisy_public", "smartphone"),
        ("call Alx", "privacy_meeting", "ar_glasses"),
        ("set timr for 5 min", "quiet_library", "private_feedback_module"),
        ("navagate to the train station", "noisy_public", "ar_glasses"),
    ]
    print("InvisiSpeech PoC — simulated BLE/VPU → Intent IR")
    print("No hardware, BLE connection, or ML model is used.\n")
    for index, (transcript, env, device) in enumerate(cases):
        result = compile_intent(transcript, _simulated_packets(index), env, device)
        print("CASE {} | transcript={!r} | environment={}".format(index + 1, transcript, env))
        print(json.dumps(result, indent=2, sort_keys=True))
        print("-" * 72)


def main(argv):
    if "--demo" in argv:
        run_demo()
        return 0

    # Minimal CLI to keep the file dependency-free and easy to embed.
    if "--text" in argv:
        pos = argv.index("--text")
        if pos + 1 >= len(argv):
            print("Error: --text requires a transcript.", file=sys.stderr)
            return 2
        transcript = argv[pos + 1]
    else:
        transcript = sys.stdin.read().strip()
    if not transcript:
        print("Usage: python invisispeech_poc_compiler.py --demo")
        print('   or: echo "turn volume up" | python invisispeech_poc_compiler.py')
        return 2

    environment = "quiet_library"
    device = "smartphone"
    if "--env" in argv and argv.index("--env") + 1 < len(argv):
        environment = argv[argv.index("--env") + 1]
    if "--device" in argv and argv.index("--device") + 1 < len(argv):
        device = argv[argv.index("--device") + 1]

    # Optional packet metadata JSON can be passed via --packets-json.
    packet_meta = {}
    if "--packets-json" in argv and argv.index("--packets-json") + 1 < len(argv):
        packet_meta = json.loads(argv[argv.index("--packets-json") + 1])
    print(json.dumps(compile_intent(transcript, packet_meta, environment, device),
                     indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
