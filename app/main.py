"""Minimal authenticated Vobiz L16 stream recorder for the HearMeOut PoC."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import wave
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import FastAPI, WebSocket, WebSocketDisconnect

RECORDINGS_DIR = Path(os.getenv("RECORDINGS_DIR", "recordings"))
CALL_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
HEX_SIG_RE = re.compile(r"^[0-9a-fA-F]{64}$")
SUPPORTED_RATES = {8000, 16000}
app = FastAPI(title="HearMeOut Vobiz Audio Bridge")


class ProtocolError(ValueError):
    pass


@dataclass(frozen=True)
class StreamMetadata:
    call_id: str
    stream_id: str
    sample_rate: int


def validate_signed_path(call_id: str, expiry_text: str, signature: str, secret: str, now: int | None = None) -> bool:
    """Validate HMAC-SHA256(call_id.expiry), requiring a future integer expiry."""
    if not CALL_ID_RE.fullmatch(call_id) or not expiry_text.isascii() or not expiry_text.isdigit():
        return False
    if not HEX_SIG_RE.fullmatch(signature) or not secret:
        return False
    try:
        expiry = int(expiry_text)
    except ValueError:
        return False
    current = int(datetime.now(timezone.utc).timestamp()) if now is None else now
    if expiry <= current:
        return False
    expected = hmac.new(secret.encode(), f"{call_id}.{expiry_text}".encode(), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature.lower())


def parse_event(raw: str | bytes) -> dict[str, Any]:
    try:
        event = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError, TypeError) as exc:
        raise ProtocolError("message is not valid JSON") from exc
    if not isinstance(event, dict) or not isinstance(event.get("event"), str):
        raise ProtocolError("event object is missing its event name")
    return event


def parse_start(event: dict[str, Any], expected_call_id: str) -> StreamMetadata:
    if event.get("event") != "start" or not isinstance(event.get("start"), dict):
        raise ProtocolError("first event must contain start metadata")
    start = event["start"]
    call_id, stream_id = start.get("callId"), start.get("streamId")
    fmt = start.get("mediaFormat")
    if not isinstance(call_id, str) or not CALL_ID_RE.fullmatch(call_id) or call_id != expected_call_id:
        raise ProtocolError("start callId is missing or does not match the signed URL")
    if not isinstance(stream_id, str) or not stream_id.strip() or len(stream_id) > 256:
        raise ProtocolError("start streamId is missing or invalid")
    if not isinstance(fmt, dict) or fmt.get("encoding") != "audio/x-l16":
        raise ProtocolError("only Vobiz audio/x-l16 streams can be recorded as WAV")
    rate = fmt.get("sampleRate")
    if isinstance(rate, bool) or not isinstance(rate, int) or rate not in SUPPORTED_RATES:
        raise ProtocolError("unsupported or missing L16 sampleRate")
    tracks = start.get("tracks")
    if tracks is not None and (not isinstance(tracks, list) or "inbound" not in tracks):
        raise ProtocolError("start event does not include the inbound track")
    return StreamMetadata(call_id, stream_id, rate)


def decode_media(event: dict[str, Any], stream_id: str) -> bytes:
    if event.get("event") != "media" or event.get("streamId") != stream_id:
        raise ProtocolError("media event has an invalid streamId")
    media = event.get("media")
    if not isinstance(media, dict) or not isinstance(media.get("payload"), str):
        raise ProtocolError("media payload is missing")
    try:
        audio = base64.b64decode(media["payload"], validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ProtocolError("media payload is not valid Base64") from exc
    if not audio:
        raise ProtocolError("media payload is empty")
    return audio


def l16_big_endian_to_wav_pcm(audio: bytes) -> bytes:
    """L16 uses signed 16-bit network (big-endian) samples; WAV PCM is little-endian."""
    if len(audio) % 2:
        raise ProtocolError("L16 payload ends with a partial 16-bit sample")
    swapped = bytearray(audio)
    swapped[0::2], swapped[1::2] = audio[1::2], audio[0::2]
    return bytes(swapped)


class WavRecorder:
    def __init__(self, metadata: StreamMetadata, directory: Path = RECORDINGS_DIR):
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        self.path = directory / f"{metadata.call_id}_{stamp}.wav"
        self.metadata = metadata
        self.total_frames = 0
        self._wav = wave.open(str(self.path), "wb")
        self._wav.setnchannels(1)
        self._wav.setsampwidth(2)
        self._wav.setframerate(metadata.sample_rate)
        self._closed = False

    def write(self, network_audio: bytes) -> None:
        pcm = l16_big_endian_to_wav_pcm(network_audio)
        frames = len(pcm) // 2
        self._wav.writeframesraw(pcm)
        self.total_frames += frames

    def close(self) -> dict[str, Any]:
        if not self._closed:
            self._wav.close()
            self._closed = True
            duration = self.total_frames / self.metadata.sample_rate
            info = {
                "call_id": self.metadata.call_id,
                "stream_id": self.metadata.stream_id,
                "sample_rate": self.metadata.sample_rate,
                "total_frames": self.total_frames,
                "duration_seconds": round(duration, 6),
                "output_file": str(self.path),
            }
            self.path.with_suffix(".json").write_text(json.dumps(info, indent=2) + "\n")
        return info


@app.websocket("/{call_id}/{expiry}/{signature}")
async def record_stream(websocket: WebSocket, call_id: str, expiry: str, signature: str) -> None:
    secret = os.getenv("BRIDGE_SECRET", "")
    if not validate_signed_path(call_id, expiry, signature, secret):
        await websocket.close(code=4401, reason="Unauthorized")
        return

    await websocket.accept()
    recorder: WavRecorder | None = None
    metadata: StreamMetadata | None = None
    try:
        first = parse_event(await websocket.receive_text())
        metadata = parse_start(first, call_id)
        recorder = WavRecorder(metadata)
        while True:
            event = parse_event(await websocket.receive_text())
            if event["event"] == "media":
                audio = decode_media(event, metadata.stream_id)
                recorder.write(audio)
            elif event["event"] == "stop":
                # Vobiz documents no inbound stop event; if one appears, treat it as terminal.
                break
            else:
                # Other documented control events carry no recording audio.
                continue
    except WebSocketDisconnect:
        pass
    except (ProtocolError, RuntimeError):
        # Keep the close path quiet: protocol payloads and signed paths may contain sensitive data.
        try:
            await websocket.close(code=4400, reason="Invalid stream data")
        except RuntimeError:
            pass
    finally:
        if recorder is not None:
            recorder.close()
