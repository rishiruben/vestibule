# Connecting cameras

Vestibule takes frames two ways. Both go through the same bridge:
1. A **change gate:** when nothing moved, no model call is made.
2. **Latest frame wins:** there's never a backlog on a slow model.
3. The **local** vision model, then change tracking, then memory.

The only frames written to disk are the ones behind each change, kept so you can check labels:
encrypted, deleted after 3 days by default, never kept for private rooms, and never reachable by
agents (Household → Saved frames).

```bash
vestibule start          # the app (http://localhost:8080) and the agent server, together
```

`vestibule start` runs two processes, `vestibule run` (cameras and the app) and `vestibule serve`
(the MCP server for agents), which share one database (`VESTIBULE_DB`, default
`~/.vestibule/vestibule.db`).

## A phone as a camera or for workouts (browser, no app)

1. Start Vestibule with the phone listener:
   ```bash
   vestibule start --phone
   ```
   Phone browsers only allow the camera on HTTPS. `--phone` serves the same app on this computer's
   network address at port 8443, with a certificate Vestibule makes for that address (kept in
   `~/.vestibule/certs`, remade if the address changes). The plain `http://localhost:8080` app is
   unchanged.
2. In the app, open **Cameras**, add a camera of type **Phone or browser**, and press
   **Pairing link for another device**. You get two links for the same pairing:
   - **As a home camera** opens `/cam`. Choose how often it checks: 2–30 s. The page compares
     frames on the phone, so an unchanged view uploads nothing (it sends a tiny "unchanged" ping instead).
   - **For workouts** opens `/workout`. Pose tracking and rep counting run on the phone; when a set
     ends, its numbers and up to 6 still frames are saved to Vestibule.
3. Send a link to the phone (AirDrop, Messages) and open it. The phone warns about the certificate
   the first time, because it was made by your computer and not a public authority: accept it for
   this address. The link stores the camera's token in that browser only, then removes it from the
   address bar.

Without `vestibule start`, the same thing is `python -m vestibule run --phone-port 8443`. You can
also use `run --host 0.0.0.0 --tls-auto`, or bring your own certificate with `run --host 0.0.0.0 --tls-cert … --tls-key …`
(`scripts/make_cert.sh` makes one with openssl).

A camera token can push frames for that one camera and nothing else. It can't read memory or
status. Running `camera pair` again issues a new token and invalidates the old one.

`/cam?synthetic=1` draws a test scene instead of using the camera. Use it to check the setup, or
whenever a test must not involve real footage.

## A snapshot camera (any URL that returns a JPEG)

This covers IP Webcam on an old Android phone (`http://<phone-ip>:8080/shot.jpg`), go2rtc, Frigate,
and Home Assistant's camera proxy:

```bash
python -m vestibule camera add porch "Porch" porch --source snapshot --url http://192.168.1.31:8080/shot.jpg --poll 15
```

If it needs a username and password, add `--secret-env VESTIBULE_CAM_PORCH` and set
`VESTIBULE_CAM_PORCH_USER` / `VESTIBULE_CAM_PORCH_PASSWORD` in the environment (for example in a
`chmod 600` `.env`). Secrets are never stored in the database, and they're redacted from errors and
status.

## Reolink cameras

Vestibule talks to Reolink cameras over **Reolink's own protocol on port 9000**, the one the Reolink
app and Home Assistant use. It does this through [reolink-aio](https://github.com/starkillerOG/reolink_aio)
(MIT). The camera's web access (HTTP/HTTPS) and RTSP can stay off; on newer firmware they often
can't be turned on from the app at all.

1. In the Reolink app, add a **view-only (guest)** user on each camera: Settings → Advanced →
   User Management → Add User.
2. Register the camera, then enter that user's name and password (hidden input, stored in a
   private file, never in the database):
   ```bash
   python -m vestibule camera add living "Living room" "living room" --source reolink --url http://192.168.1.50 --poll 30
   python -m vestibule camera secret living
   python -m vestibule camera test living      # one frame; reports size only, nothing is shown or saved
   ```

**Privacy mode:** if the camera's privacy switch is on, it won't give a picture. Vestibule counts that as
"blocked", not as an error, and doesn't index anything.

**Pan sweeps:** a sweep or a lights-on change triggers one model call. The change tracker needs a change
to persist across frames, so a 10-second sweep doesn't index as a real change.

## Rules

- **LAN only.** Snapshot and Reolink URLs must be loopback or LAN addresses, the same rule as the
  vision model. A public camera URL is refused.
- **Model must be local.** If the vision model address isn't local, the first frame stops the whole
  bridge with a privacy error.
- **Status.** Per-camera counters (polled, unchanged, described, dropped, errors, model p50/p95):
  `curl localhost:8080/api/status`. Only this machine can see them.
- **Pause everything.** `curl -X POST localhost:8080/api/pause` (`/api/resume` to restart), or turn
  off one camera with `python -m vestibule camera disable <id>`.
