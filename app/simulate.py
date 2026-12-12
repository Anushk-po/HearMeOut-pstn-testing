"""Send representative simulated Vobiz events to a running local bridge."""

import asyncio
import base64
import hashlib
import hmac
import json
import os
import time
import uuid

from websockets.asyncio.client import connect


async def main() -> None:
    secret = os.environ["BRIDGE_SECRET"]
    call_id = "sim_" + uuid.uuid4().hex
    stream_id = "sim-stream-" + uuid.uuid4().hex
    expiry = str(int(time.time()) + 120)
    signature = hmac.new(secret.encode(), f"{call_id}.{expiry}".encode(), hashlib.sha256).hexdigest()
    url = f"ws://127.0.0.1:8000/{call_id}/{expiry}/{signature}"
    async with connect(url) as websocket:
        await websocket.send(json.dumps({"sequenceNumber": 0, "event": "start", "start": {
            "callId": call_id, "streamId": stream_id,
            "accountId": "simulated", "tracks": ["inbound"],
            "mediaFormat": {"encoding": "audio/x-l16", "sampleRate": 16000}}, "extra_headers": "{}"}))
        # Repeated 20 ms-shaped (640 byte) synthetic signed L16 payloads.
        # Data is deterministic test audio, not a recording of a real call.
        frame = (b"\x10\x00\x20\x00" * 160)
        for index in range(50):
            await websocket.send(json.dumps({"sequenceNumber": index + 1,
                "streamId": stream_id, "event": "media",
                "media": {"track": "inbound", "timestamp": str(index * 20), "chunk": index,
                          "payload": base64.b64encode(frame).decode()}}))


if __name__ == "__main__":
    asyncio.run(main())
