# Connecting cameras

Each camera watches one room. Add them in the app under **Settings, Cameras, Add a camera**.

Whatever the camera, a picture goes the same way:

1. **Did anything change?** When nothing moved, the model isn't asked.
2. **The newest picture wins.** When the model is slow, older pictures are skipped, so it never falls behind.
3. **Your local model** describes it, Vestibule compares that with before, and what changed is written down.

Pictures aren't kept, except the one behind each change, so you can check it. Those are encrypted, deleted
after 3 days unless you choose otherwise, and never made for private rooms. See **Settings, Pictures and history**.

`vestibule` below is `.venv/bin/vestibule`. It keeps everything in `~/.vestibule`. Set `VESTIBULE_DB` to put
the database elsewhere.

## An old phone or tablet

There's nothing to install: the phone's browser sends the pictures.

1. Start Vestibule with `vestibule start --phone`. Phones only allow their camera on secure pages, so this
   also answers on your home network over HTTPS (port 8443, or the next free one), with a certificate that
   Vestibule makes for this computer.
2. Add a camera, choose **A phone or tablet** and say which room it watches. Point the phone's own camera at
   the code you get.
3. The phone warns about the certificate, because your own computer made it. Choose to go on, allow the
   camera, and stand the phone where it sees the room. Keep the page open. The screen can dim.

The page compares pictures on the phone itself, so it uploads nothing while the view stays the same. The
code holds a key for that one camera, which can only send pictures. It can't read anything. Making a new
code under **Set up, Connect a phone** stops the old one.

To use the app itself on your phone, or to count reps with it, add the phone under **Settings, Phones and
laptops**. Then open **Workouts** on it. Reps are counted on the phone, and when a set ends its numbers and
up to 6 still pictures are kept.

`/cam?synthetic=1` draws a test scene instead of using the camera, to check that everything works without
real footage.

## Any camera with a still-picture address

This covers IP Webcam on an Android phone (`http://<phone>:8080/shot.jpg`), go2rtc, Frigate, and Home
Assistant's camera proxy. In the app, choose **A camera on your network**, then **Another camera with a
still-picture address**. Or from the command line:

```bash
vestibule camera add porch "Porch" porch --source snapshot --url http://192.168.1.31:8080/shot.jpg --poll 15
```

The password goes into a private file on this computer. To keep it in the environment instead, add `--secret-env VESTIBULE_CAM_PORCH` and set
`VESTIBULE_CAM_PORCH_USER` / `VESTIBULE_CAM_PORCH_PASSWORD` in the environment (for example in a
`chmod 600` `.env`). Secrets are never stored in the database, and they're redacted from errors and
status.

## Reolink

Vestibule talks to Reolink cameras over **Reolink's own protocol on port 9000**, the one the Reolink
app and Home Assistant use. It does this through [reolink-aio](https://github.com/starkillerOG/reolink_aio)
(MIT). The camera's web access (HTTP/HTTPS) and RTSP can stay off; on newer firmware they often
can't be turned on from the app at all.

1. In the Reolink app, add a **view-only (guest)** user on each camera: Settings → Advanced →
   User Management → Add User.
2. In Vestibule, add **A camera on your network**, choose **Reolink**, and give its address and that user's name
   and password. It tries the camera and shows you the picture. Or from the command line:
   ```bash
   vestibule camera add living "Living room" "living room" --source reolink --url http://192.168.1.50 --poll 30
   vestibule camera secret living        # asks for the name and password, and keeps them in a private file
   vestibule camera test living          # takes one picture and tells you its size. Nothing is kept
   ```

**Privacy mode:** if the camera's privacy switch is on, it won't give a picture. Vestibule counts that as
"blocked", not as an error, and doesn't index anything.

**Pan sweeps:** a sweep or a lights-on change triggers one model call. The change tracker needs a change
to persist across frames, so a 10-second sweep doesn't index as a real change.

## Good to know

- **Home addresses only.** A camera has to be on this computer or your home network. A public address is refused.
- **The model has to be at home too.** If its address isn't, the cameras stop with an error, and no picture is sent.
- **Pause.** The **Cameras** switch in the app stops all of them. Each has its own switch under
  **Settings, Cameras**, or `vestibule camera disable <id>`.
- **Counters.** Pictures taken, unchanged, described and skipped, per camera, with how long the model takes:
  `curl localhost:8080/api/status`, on this computer only.
