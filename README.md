# HearMeOut Vobiz PSTN Bridge — Milestone 1a

Temporary audio transport PoC. The FastAPI service authenticates a per-call WebSocket URL, validates Vobiz stream metadata, and writes inbound L16 audio to mono PCM WAV. It does not connect to Agora or alter iPhone/call lifecycle behavior.

## Vobiz protocol findings

Verified against Vobiz's live pages, read 2026-12-12:

- [`Stream Events`](https://vobiz.ai/docs/xml/stream/stream-events) says Vobiz opens the WebSocket, then sends a `start` event with `start.callId`, `start.streamId`, and `start.mediaFormat`; `media.payload` is Base64 raw audio, one roughly 20 ms frame about 50 times/second. A caller hangup closes the socket; there is no inbound `stop` event.
- [`Initiate a WebSocket Audio Stream`](https://vobiz.ai/docs/xml/stream/initiate) says the WebSocket URL is the `<Stream>` element's text, must be publicly reachable, and an inbound connection has the first `start` event after upgrade. It says custom extra headers arrive only inside the `start` event and the handshake doesn't carry Authorization/custom headers.
- [`Audio formats`](https://www.vobiz.ai/docs/xml/stream/audio-formats) confirms inbound `audio/x-l16` at 8 or 16 kHz, identifies `start.mediaFormat.encoding` as `audio/x-l16`, and documents `sampleRate` and 20 ms byte examples (640 bytes for 16 kHz L16).
- The Vobiz pages reviewed do not explicitly state L16 byte order. L16 is defined by [RFC 3551](https://www.rfc-editor.org/rfc/rfc3551.html) as signed 16-bit samples in network byte order (most-significant byte first). The recorder applies that standard and swaps bytes for WAV's little-endian PCM. This is an informed protocol interpretation; a real call is needed to confirm Vobiz's implementation matches the standard.
- The Stream Events page documents outbound `playAudio` JSON with `streamId`, `media.contentType`, `media.sampleRate`, and Base64 `media.payload`; it requires bidirectional streaming. Outbound playback is not implemented here.

No real Vobiz call has been made. Simulated compatibility checks are not proof of Vobiz interoperability.

## Setup and run

Use the existing `.venv`; no environment recreation is needed.

```bash
cp .env.example .env
# Edit .env and set a long random BRIDGE_SECRET. Keep it out of source control.
set -a
. ./.env
set +a
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
```

The bridge refuses all stream connections until `BRIDGE_SECRET` is set. Do not expose it via plain `ws://` outside loopback. The path signature expires after two minutes and is checked before the WebSocket upgrade is accepted.

### Simulated local stream

In a second terminal, load the same local `.env` and run:

```bash
set -a
. ./.env
set +a
.venv/bin/python -m app.simulate
```

This sends a simulated `start` event and 50 synthetic 640-byte L16 media frames over a locally signed WebSocket URL. It exercises the server path without PSTN/Vobiz. A resulting `sim_*.wav` and JSON sidecar should appear under `recordings/`.

Run the unit tests with:

```bash
.venv/bin/python -m unittest discover -s tests -v
```

## Public WSS endpoint

### Render deployment

`render.yaml` defines a Render Python web service. It installs `requirements.txt` and starts `app.main:app` on `0.0.0.0:$PORT`; Render supplies public HTTPS and WebSocket support. Uvicorn access logging is disabled because signed request paths are bearer credentials. `BRIDGE_SECRET` is deliberately marked `sync: false`, so enter it in the Render dashboard rather than committing it to the Blueprint.

This directory must be pushed to a Git provider and connected to Render before Render can deploy it. Create a new Blueprint from the repository, add `BRIDGE_SECRET` in the service's Environment page using the value from your local, git-ignored `.env`, then save and deploy. Render assigns the actual `https://<service>.onrender.com` URL after deployment; only then use its `wss://` equivalent as `BRIDGE_WSS`. The service has no persistent disk configured, so recordings are temporary and can be lost when the instance is replaced.

Vobiz cannot reach WSL2's `localhost`. For a real call, expose port 8000 through a public WSS tunnel or deploy the service on a host with TLS. For a temporary Cloudflare Quick Tunnel, install `cloudflared` in WSL2, keep the bridge running, then run this in another WSL2 terminal:

```bash
cloudflared tunnel --url http://localhost:8000
```

It prints a temporary `https://<random>.trycloudflare.com` URL. Use the matching `wss://<random>.trycloudflare.com` as `BRIDGE_WSS` and keep the tunnel command running during the test call. The tunnel endpoint is public; the bridge still requires the short-lived signed URL.

For a persistent hostname, configure a named Cloudflare Tunnel route to `http://localhost:8000` instead:

1. Keep the bridge running on `0.0.0.0:8000` inside WSL2.
2. Configure the tunnel hostname (for example `bridge.example.com`) to forward HTTPS/WSS traffic to `http://localhost:8000` on the machine where the tunnel runs. If the tunnel agent runs outside WSL2, configure a host-reachable WSL address or run the bridge on the host side. Verify an external WSS handshake reaches the bridge before calling.
3. Set `BRIDGE_WSS=wss://bridge.example.com` in the `pstn-inbound` Edge Function's secret configuration. Keep the same `BRIDGE_SECRET` value in the Edge Function secret store and the bridge environment. Never put the secret itself in the URL.
4. Ensure the tunnel preserves WebSocket upgrades and does not print full request paths; the path includes the short-lived signature.

Any public exposure requires TLS and authentication. The HMAC URL is a short-lived bearer credential; do not share it or log it.

## Edge Function integration (not applied)

The source file `supabase/functions/pstn-inbound/index.ts` is not present in this workspace, and this directory is not a Git checkout. No Edge Function or unrelated file was created or changed. In the existing `<Stream>` XML branch, replace only the current WebSocket text URL with a generated URL. Add this helper where the function's existing helpers live:

```ts
async function hmacHex(secret: string, message: string): Promise<string> {
  const key = await crypto.subtle.importKey(
    "raw",
    new TextEncoder().encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const signature = await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(message));
  return Array.from(new Uint8Array(signature), (byte) => byte.toString(16).padStart(2, "0")).join("");
}
```

In the existing branch, using its existing `callId` and `escXml`:

```ts
const bridgeWss = Deno.env.get("BRIDGE_WSS");
const bridgeSecret = Deno.env.get("BRIDGE_SECRET");
if (!bridgeWss || !bridgeSecret) throw new Error("Bridge configuration is missing");
const exp = Math.floor(Date.now() / 1000) + 120;
const sig = await hmacHex(bridgeSecret, `${callId}.${exp}`);
const url = escXml(`${bridgeWss.replace(/\/$/, "")}/${callId}/${exp}/${sig}`);
```

Keep the existing `<Stream bidirectional="true" keepCallAlive="true" contentType="audio/x-l16;rate=16000">${url}</Stream>` structure and other call behavior as-is. The function must store its `BRIDGE_SECRET` and `BRIDGE_WSS` with its secret-management mechanism; use the same secret as the running bridge. The source project's exact helper conventions and the shape/type of `callId` still need checking when that source is available.

## Make a real test call

After the Edge Function change is applied and deployed, the WSS endpoint is reachable, and both sides have matching secrets:

1. Start the bridge and leave it running.
2. Make an inbound call from a phone to the configured Vobiz virtual number.
3. Answer through the existing HearMeOut inbound flow and speak for several seconds.
4. Hang up, then check `recordings/` for the call ID's WAV and JSON sidecar. Open the WAV in a player and confirm it is audible.

The WAV is saved in `recordings/` (default relative to the service working directory); sidecar metadata records call ID, stream ID, rate, total frames, duration, and output path. Recordings, sidecars, `.env`, and virtual environments are git-ignored.
