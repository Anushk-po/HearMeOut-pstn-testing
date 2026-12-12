import base64
import json
import tempfile
import unittest
import wave
from pathlib import Path

from app.main import (
    ProtocolError,
    StreamMetadata,
    WavRecorder,
    decode_media,
    l16_big_endian_to_wav_pcm,
    parse_event,
    parse_start,
    validate_signed_path,
)


class BridgeTests(unittest.TestCase):
    def test_signature_valid_expired_malformed_and_tampered(self):
        import hashlib
        import hmac

        secret, call_id, expiry = "test-secret", "call_123", "200"
        sig = hmac.new(secret.encode(), f"{call_id}.{expiry}".encode(), hashlib.sha256).hexdigest()
        self.assertTrue(validate_signed_path(call_id, expiry, sig, secret, now=100))
        self.assertFalse(validate_signed_path(call_id, expiry, sig, secret, now=200))
        self.assertFalse(validate_signed_path("../bad", expiry, sig, secret, now=100))
        self.assertFalse(validate_signed_path(call_id, expiry, sig[:-1] + "0", secret, now=100))

    def test_parse_start_and_reject_missing_metadata(self):
        start = {"event": "start", "start": {"callId": "call_123", "streamId": "stream-1",
                 "tracks": ["inbound"], "mediaFormat": {"encoding": "audio/x-l16", "sampleRate": 16000}}}
        self.assertEqual(parse_start(start, "call_123"), StreamMetadata("call_123", "stream-1", 16000))
        with self.assertRaises(ProtocolError):
            parse_start({"event": "start", "start": {"callId": "call_123"}}, "call_123")
        with self.assertRaises(ProtocolError):
            parse_event("not-json")

    def test_media_base64_decode_and_reject_invalid(self):
        audio = b"\x12\x34\xfe\xdc"
        event = {"event": "media", "streamId": "stream-1", "media": {"payload": base64.b64encode(audio).decode()}}
        self.assertEqual(decode_media(event, "stream-1"), audio)
        event["media"]["payload"] = "not base64!"
        with self.assertRaises(ProtocolError):
            decode_media(event, "stream-1")

    def test_conversion_and_wave_output(self):
        self.assertEqual(l16_big_endian_to_wav_pcm(b"\x12\x34\xfe\xdc"), b"\x34\x12\xdc\xfe")
        with self.assertRaises(ProtocolError):
            l16_big_endian_to_wav_pcm(b"\x01")
        with tempfile.TemporaryDirectory() as tmp:
            rec = WavRecorder(StreamMetadata("call_123", "stream-1", 8000), Path(tmp))
            rec.write(b"\x00\x01\xff\xff")
            info = rec.close()
            self.assertEqual(info["total_frames"], 2)
            self.assertEqual(info["duration_seconds"], 0.00025)
            with wave.open(info["output_file"], "rb") as wav:
                self.assertEqual((wav.getnchannels(), wav.getsampwidth(), wav.getframerate(), wav.getnframes()), (1, 2, 8000, 2))
                self.assertEqual(wav.readframes(2), b"\x01\x00\xff\xff")
            meta = json.loads(Path(info["output_file"]).with_suffix(".json").read_text())
            self.assertEqual(meta["stream_id"], "stream-1")


if __name__ == "__main__":
    unittest.main()
