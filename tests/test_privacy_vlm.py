import asyncio
import io
import json

import httpx
import pytest
from PIL import Image

from vestibule.privacy import PrivacyError, Provenance, check_frame_destination, is_local_url
from vestibule.vlm import VLMConfig, describe, prepare_image


def _jpeg(w=1600, h=900, exif_gps=False) -> bytes:
    im = Image.new("RGB", (w, h), (120, 80, 40))
    out = io.BytesIO()
    if exif_gps:
        exif = Image.Exif()
        exif[0x010F] = "SecretCam"  # Make
        im.save(out, format="JPEG", exif=exif)
    else:
        im.save(out, format="JPEG")
    return out.getvalue()


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:13305/v1", "http://localhost:13305/v1", "http://[::1]:8000/v1",
    "http://192.168.1.20:13305/v1", "http://10.1.2.3:13305/v1", "http://172.16.4.2/v1",
    "http://lemonade.local:13305/v1",
])
def test_local_urls_allowed(url):
    assert is_local_url(url)
    check_frame_destination(Provenance.HOME, url)


@pytest.mark.parametrize("url", [
    "https://api.example.com/v1", "http://8.8.8.8/v1", "http://internal.corp/v1",
    "http://0.0.0.0:13305/v1", "ftp://127.0.0.1/v1", "not a url", "http://224.0.0.1/v1",
])
def test_public_urls_refused_for_home_frames(url):
    assert not is_local_url(url)
    with pytest.raises(PrivacyError):
        check_frame_destination(Provenance.HOME, url)


def test_public_frames_may_go_to_cloud():
    check_frame_destination(Provenance.PUBLIC, "https://api.example.com/v1")


def test_prepare_image_downscales_and_strips_exif():
    out = prepare_image(_jpeg(exif_gps=True), max_side=768)
    with Image.open(io.BytesIO(out)) as im:
        assert max(im.size) == 768
        assert len(im.getexif()) == 0


def _client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _reply(content, **msg):
    return httpx.Response(200, json={"model": "m", "choices": [{"message": {"content": content, **msg}}]})


def test_home_frame_to_cloud_never_touches_network():
    calls = []

    def handler(req):
        calls.append(req)
        return _reply("{}")

    cfg = VLMConfig(base_url="https://cloud.example.com/v1", model="m")
    with pytest.raises(PrivacyError):
        asyncio.run(describe(_jpeg(), provenance=Provenance.HOME, config=cfg, client=_client(handler)))
    assert calls == []


def test_describe_parses_and_normalizes():
    seen = {}

    def handler(req):
        seen["body"] = json.loads(req.content)
        return _reply('```json\n{"summary": "A dog naps", "people": 0, '
                      '"pets": [{"kind": "dog", "activity": "sleeping"}], "room": "lounge"}\n```')

    cfg = VLMConfig(base_url="http://127.0.0.1:13305/v1", model="m")
    res = asyncio.run(describe(_jpeg(), provenance=Provenance.HOME, config=cfg, client=_client(handler)))
    assert res.ok, res.error
    assert res.scene.pets[0].kind == "dog" and res.scene.room == "living room"
    body = seen["body"]
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    seen, asked = body["messages"][0]["content"]                       # the picture first: small models invent less that way
    assert seen["image_url"]["url"].startswith("data:image/jpeg;base64,") and asked["type"] == "text"


def test_describe_reports_reasoning_only_and_non_json():
    cfg = VLMConfig(base_url="http://127.0.0.1:13305/v1", model="m")
    r1 = asyncio.run(describe(_jpeg(), provenance=Provenance.HOME, config=cfg,
                              client=_client(lambda req: _reply("", reasoning_content="hmm"))))
    assert not r1.ok and "reasoning" in r1.error
    r2 = asyncio.run(describe(_jpeg(), provenance=Provenance.HOME, config=cfg,
                              client=_client(lambda req: _reply("I see a dog."))))
    assert not r2.ok and r2.error == "answer was not JSON"


def test_describe_handles_server_error_and_bad_image():
    cfg = VLMConfig(base_url="http://127.0.0.1:13305/v1", model="m")
    r = asyncio.run(describe(_jpeg(), provenance=Provenance.HOME, config=cfg,
                             client=_client(lambda req: httpx.Response(500))))
    assert not r.ok and "model call failed" in r.error
    r = asyncio.run(describe(b"not an image", provenance=Provenance.HOME, config=cfg,
                             client=_client(lambda req: _reply("{}"))))
    assert not r.ok and "unreadable image" in r.error
