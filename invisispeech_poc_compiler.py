#!/usr/bin/env python3
# Copyright (c) 2026 Bhawna Ahirwar
# Licensed under the MIT License. See LICENSE file in the project root.
"""
InvisiSpeech PoC Compiler
-------------------------
A dependency-free software adapter from decoded silent-speech text plus BLE/VPU
packet metadata to deterministic Intent IR JSON.

This is a research prototype, not a Whisper decoder, BLE stack, or safety-critical
command recognizer. It does not modify or emulate the InvisiSpeech hardware.
"""

import difflib
import json
import re
import sys
import time


__version__ = "1.1.0"
__author__ = "Bhawna Ahirwar"
TARGET_COMPILER_MS = 200.0

# Closed-set intent vocabulary aligned to the Appendix A.1 task examples.
# Keep phrases explicit and inspectable; this is not an open-vocabulary NLU model.
COMMANDS = {
    "smart_home_on": [
        "turn on the lights", "turn on lights", "switch on the lights",
    ],
    "smart_home_off": [
        "turn off the tv", "turn off tv", "turn off the lights",
        "turn off lights", "switch off the tv",
    ],
    "arm_security_system": [
        "arm the security system", "arm security system",
    ],
    "skip_forward": [
        "skip forward", "skip forward seconds", "fast forward",
    ],
    "pause_media": [
        "pause the tv", "pause tv", "pause playback",
    ],
    "send_message": [
        "text", "send message", "message",
    ],
    "answer_call": [
        "answer the phone", "answer phone", "pick up the phone",
    ],
    "knowledge_query": [
        "what is the latest quarterly revenue",
        "latest quarterly revenue",
        "what is the quarterly revenue",
    ],
    "navigate": [
        "get direction to", "get directions to", "directions to",
        "navigate to", "take me to", "route to",
    ],
    # Retained baseline commands from the original prototype.
    "volume_up": ["volume up", "increase volume", "turn it up", "louder"],
    "volume_down": ["volume down", "decrease volume", "turn it down", "quieter"],
    "play_pause": ["play", "pause", "play pause", "toggle playback"],
    "next_track": ["next song", "next track", "skip", "skip song"],
    "previous_track": ["previous song", "previous track", "go back", "back song"],
    "call_contact": ["call", "phone"],
    "set_timer": ["set timer", "timer"],
    "weather": ["weather", "forecast"],
    "open_app": ["open app", "launch"],
    "unknown": [],
}

# Deterministic phonetic/noise normalization. Phrase-level aliases are applied
# before token-level fuzzy correction to preserve the intended benchmark utterances.
TOKEN_ALIASES = {
    "volum": "volume", "volumne": "volume", "loder": "louder",
    "louderr": "louder", "paly": "play", "plaay": "play",
    "paus": "pause", "pasue": "pause", "nex": "next", "nxt": "next",
    "trak": "track", "trac": "track", "skp": "skip",
    "frwrd": "forward", "thirt": "thirty", "secnds": "seconds",
    "cal": "call", "kall": "call", "masege": "message",
    "mesage": "message", "timr": "timer", "tmer": "timer",
    "wether": "weather", "wheather": "weather",
    "navagate": "navigate", "direcsions": "directions",
    "direcion": "direction", "directn": "direction",
    "directon": "direction", "hm": "home",
}

ENVIRONMENT_THRESHOLDS = {
    "quiet_library": 0.65,
    "noisy_public": 0.70,
    "privacy_meeting": 0.75,
    "walking_motion": 0.85,
}
ENVIRONMENTS = set(ENVIRONMENT_THRESHOLDS)
DEVICES = {"smartphone", "ar_glasses", "private_feedback_module"}


def _clean(text):
    """Normalize punctuation/spacing without changing the source transcript."""
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9' ]+", " ", str(text).lower())).strip()


def normalize_transcript(raw_text):
    """Apply explicit phonetic aliases, then conservative token-level correction."""
    text = _clean(raw_text)
    for wrong, right in sorted(TOKEN_ALIASES.items(), key=lambda item: -len(item[0])):
        text = re.sub(r"\b" + re.escape(wrong) + r"\b", right, text)

    vocabulary = set()
    for phrases in COMMANDS.values():
        for phrase in phrases:
            vocabulary.update(phrase.split())
    vocabulary.update({
        "call", "message", "timer", "weather", "navigate", "volume",
        "up", "down", "play", "pause", "next", "previous", "track",
        "song", "skip", "forward", "open", "app", "to", "the", "it",
        "for", "minutes", "minute", "seconds", "second", "in",
        "directions", "direction", "send", "set", "turn", "on", "off",
        "lights", "light", "tv", "arm", "security", "system", "text",
        "mom", "by", "location", "answer", "phone", "what", "is",
        "latest", "quarterly", "revenue", "of", "apple", "home",
        "thirty", "30", "fast",
    })

    corrected = []
    for token in text.split():
        if token in vocabulary or len(token) < 4 or token.isdigit():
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
            "sample_rate_hz": int(frame.get(
                "sample_rate_hz", packet_meta.get("sample_rate_hz", 8000))),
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
        "ambient_noise_db": packet_meta.get("ambient_noise_db"),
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
        "note": "Compiler timing excludes BLE transport and Whisper/decoder latency.",
    }


_NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40,
    "fifty": 50, "sixty": 60,
}


def _extract_slots(intent, text):
    slots = {}
    if intent == "call_contact":
        match = re.search(r"\b(?:call|phone)\s+(.+)$", text)
        if match:
            slots["contact"] = match.group(1).strip()
    elif intent == "send_message":
        # Benchmark form: "Text Mom by location" -> contact + context.
        match = re.search(r"\btext\s+([a-z][a-z0-9 ]*?)(?:\s+by\s+(.+))?$", text)
        if match:
            contact = match.group(1).strip()
            context = match.group(2).strip() if match.group(2) else None
            if context:
                slots["contact"] = contact.title()
                slots["context"] = context
            else:
                slots["recipient_or_content"] = contact
        else:
            match = re.search(r"\b(?:to|message)\s+([a-z][a-z0-9 ]+)", text)
            if match:
                value = re.sub(r"\s+(?:saying|that says|to say)\s+.*$", "",
                               match.group(1).strip())
                slots["recipient_or_content"] = value
    elif intent == "set_timer":
        match = re.search(
            r"\b(\d{1,3}|zero|one|two|three|four|five|six|seven|eight|nine|ten|"
            r"fifteen|twenty|thirty|forty|fifty|sixty)\s*"
            r"(seconds?|secs?|minutes?|mins?|hours?|hrs?)\b", text)
        if match:
            amount = _NUMBER_WORDS.get(match.group(1), match.group(1))
            unit = match.group(2)
            canonical = "seconds" if unit.startswith("sec") else (
                "hours" if unit.startswith(("hour", "hr")) else "minutes")
            slots.update({"duration": int(amount), "unit": canonical})
    elif intent == "skip_forward":
        match = re.search(
            r"\b(?:skip\s+forward|fast\s+forward)\s+"
            r"(\d{1,3}|zero|one|two|three|four|five|six|seven|eight|nine|ten|"
            r"fifteen|twenty|thirty|forty|fifty|sixty)\s*"
            r"(seconds?|secs?|minutes?|mins?)\b", text)
        if match:
            amount = _NUMBER_WORDS.get(match.group(1), match.group(1))
            slots.update({"duration": int(amount), "unit":
                          "seconds" if match.group(2).startswith("sec") else "minutes"})
    elif intent == "navigate":
        match = re.search(r"\b(?:to|for)\s+(.+)$", text)
        if match:
            slots["destination"] = match.group(1).strip()
    elif intent == "knowledge_query":
        match = re.search(r"\b(?:revenue|of)\s+(?:of\s+)?([a-z][a-z0-9& .'-]*)$", text)
        if match:
            slots["entity"] = match.group(1).strip().title()
        slots["query"] = text
    elif intent == "open_app":
        match = re.search(r"\b(?:open app|launch|open)\s+(.+)$", text)
        if match:
            slots["app"] = match.group(1).strip()
    return slots


def _select_intent(normalized):
    """Prefer the longest explicit phrase; use a bounded fuzzy fallback."""
    candidates = []
    for intent, phrases in COMMANDS.items():
        for phrase in phrases:
            if phrase and re.search(r"\b" + re.escape(phrase) + r"\b", normalized):
                candidates.append((len(phrase.split()), len(phrase), intent, phrase))
    if candidates:
        candidates.sort(key=lambda row: (-row[0], -row[1], row[2]))
        return candidates[0][2], candidates[0][3], 0.98

    choices = [(phrase, intent) for intent, phrases in COMMANDS.items()
               for phrase in phrases if phrase]
    best = difflib.get_close_matches(
        normalized, [phrase for phrase, _ in choices], n=1, cutoff=0.58)
    if best:
        phrase = best[0]
        intent = next(item for candidate, item in choices if candidate == phrase)
        score = difflib.SequenceMatcher(None, normalized, phrase).ratio()
        return intent, phrase, round(min(0.90, score), 3)
    return "unknown", None, 0.0


def route_feedback(environment, intent, confidence):
    """Select private feedback and enforce the environment-specific threshold."""
    mode = environment if environment in ENVIRONMENTS else "quiet_library"
    threshold = ENVIRONMENT_THRESHOLDS[mode]
    requires_confirmation = confidence < threshold

    if requires_confirmation:
        cue = {
            "channel": "private_haptic",
            "pattern": "confirm_tap_haptic",
            "intensity": "low",
            "display": "none",
            "speech": "disabled",
            "reason": "below_environment_confidence_threshold",
            "confirmation_required": True,
            "auto_execution_allowed": False,
        }
    elif mode == "quiet_library":
        cue = {
            "channel": "private_haptic",
            "pattern": "two_short_pulses",
            "intensity": "low",
            "display": "none",
            "speech": "disabled",
            "reason": "discreet_acknowledgement",
            "confirmation_required": False,
            "auto_execution_allowed": True,
        }
    elif mode in {"noisy_public", "walking_motion"}:
        cue = {
            "channel": "private_haptic",
            "pattern": "one_medium_pulse",
            "intensity": "medium" if mode == "noisy_public" else "low",
            "display": "none",
            "speech": "disabled",
            "reason": "discreet_acknowledgement",
            "confirmation_required": False,
            "auto_execution_allowed": True,
        }
    else:  # privacy_meeting
        cue = {
            "channel": "ar_hud_micro_prompt",
            "pattern": "subtle_edge_tick",
            "intensity": "minimal",
            "display": "glanceable_private_confirmation",
            "speech": "disabled",
            "reason": "discreet_acknowledgement",
            "confirmation_required": False,
            "auto_execution_allowed": True,
        }
    return cue


def compile_intent(raw_text, packet_meta=None, environment="quiet_library",
                   target_device="smartphone"):
    """Compile decoded transcript to a stable JSON-serializable Intent IR dict."""
    started = time.perf_counter()
    packet_info = parse_vpu_packets(packet_meta)
    cleaned = _clean(raw_text)
    normalized = normalize_transcript(raw_text)
    intent, matched_phrase, confidence = _select_intent(normalized)

    # Explicit phonetic repairs reduce confidence while retaining the corrected
    # phrase. This makes the walking-motion demo fall below its stricter threshold.
    if normalized != cleaned and intent != "unknown":
        confidence = min(confidence, 0.82)

    slots = _extract_slots(intent, normalized)
    if intent == "unknown":
        status = "needs_clarification"
    elif intent in {"call_contact", "send_message", "set_timer", "navigate",
                    "open_app", "skip_forward"} and not slots:
        status = "needs_slot"
        confidence = min(confidence, 0.62)
    else:
        status = "ready"

    mode = environment if environment in ENVIRONMENTS else "quiet_library"
    threshold = ENVIRONMENT_THRESHOLDS[mode]
    cue = route_feedback(mode, intent, confidence)
    if intent != "unknown" and confidence < threshold:
        status = "needs_haptic_confirmation"

    device = target_device if target_device in DEVICES else "smartphone"
    finished = time.perf_counter()

    return {
        "schema": "invisispeech.intent_ir.v1",
        "intent": intent,
        "slots": slots,
        "confidence": round(confidence, 3),
        "confidence_threshold": threshold,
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
            "ambient_noise_db": packet_info["ambient_noise_db"],
        },
        "target_device": device,
        "environment_mode": mode,
        "private_feedback_cue": cue,
        "latency": track_latency(packet_info, started, finished),
    }


def _simulated_packets(seed, ambient_noise_db=None):
    """Deterministic metadata only; no audio samples or hardware connection."""
    packets = {
        "transport": "BLE", "mcu": "NINA-B306", "codec": "ADPCM",
        "sample_rate_hz": 8000,
        "capture_started_ms": 1000 + seed * 100,
        "host_received_ms": 1018 + seed * 100,
        "frames": [
            {"seq": seed * 2, "timestamp_ms": 1000 + seed * 100, "payload_bytes": 20},
            {"seq": seed * 2 + 1, "timestamp_ms": 1010 + seed * 100, "payload_bytes": 18},
        ],
    }
    if ambient_noise_db is not None:
        packets["ambient_noise_db"] = ambient_noise_db
    return packets


def run_demo():
    cases = [
        ("Turn on the lights", "quiet_library", "private_feedback_module", None),
        ("skp frwrd thirt secnds", "noisy_public", "smartphone", 70),
        ("What is the latest quarterly revenue of Apple?",
         "privacy_meeting", "ar_glasses", None),
        ("Text Mom by location", "privacy_meeting", "ar_glasses", None),
        ("get directn to hm", "walking_motion",
         "private_feedback_module", None),
    ]
    print("InvisiSpeech PoC — simulated BLE/VPU → Intent IR")
    print("No hardware, BLE connection, or ML model is used.\n")
    for index, (transcript, env, device, noise_db) in enumerate(cases):
        result = compile_intent(
            transcript, _simulated_packets(index, noise_db), env, device)
        suffix = " | ambient_noise_db={} dB".format(noise_db) if noise_db is not None else ""
        print("CASE {} | transcript={!r} | environment={}{}".format(
            index + 1, transcript, env, suffix))
        print(json.dumps(result, indent=2, sort_keys=True))
        print("-" * 72)


def main(argv):
    if "--version" in argv:
        print(json.dumps({
            "name": "InvisiSpeech PoC Compiler",
            "version": __version__,
            "author": __author__,
            "schema": "invisispeech.intent_ir.v1",
        }, indent=2, sort_keys=True))
        return 0
    if "--demo" in argv:
        run_demo()
        return 0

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
        print('   or: echo "turn on the lights" | python invisispeech_poc_compiler.py')
        print("   or: python invisispeech_poc_compiler.py --version")
        return 2

    environment = "quiet_library"
    device = "smartphone"
    if "--env" in argv and argv.index("--env") + 1 < len(argv):
        environment = argv[argv.index("--env") + 1]
    if "--device" in argv and argv.index("--device") + 1 < len(argv):
        device = argv[argv.index("--device") + 1]

    packet_meta = {}
    if "--packets-json" in argv and argv.index("--packets-json") + 1 < len(argv):
        packet_meta = json.loads(argv[argv.index("--packets-json") + 1])
    print(json.dumps(
        compile_intent(transcript, packet_meta, environment, device),
        indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
