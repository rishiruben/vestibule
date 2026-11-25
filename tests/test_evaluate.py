import io

from PIL import Image

from vestibule.evaluate import degrade, score, summarize
from vestibule.scene import normalize

LABEL = {"people": [1, 1], "pets": [], "rooms": ["kitchen"],
         "objects": [["pot", "pan"], ["spoon"]], "activity": ["cook", "stir"]}


def test_score_perfect_and_wrong():
    good = normalize({"summary": "A woman stirs a pot", "people": {"count": 1, "activities": ["cooking"]},
                      "objects": [{"name": "pot", "location": "stove"}, {"name": "wooden spoon"}],
                      "room": "kitchen"})
    s = score(good, LABEL)
    assert s["people_ok"] and s["presence_ok"] and s["pets_ok"] and s["room_ok"] and s["activity_ok"]
    assert (s["objects_hit"], s["objects_total"]) == (2, 2)

    bad = normalize({"people": 0, "pets": [{"kind": "cat"}], "room": "garage"})
    s = score(bad, LABEL)
    assert not s["people_ok"] and not s["presence_ok"] and not s["pets_ok"] and not s["room_ok"]
    assert s["objects_hit"] == 0 and s["activity_ok"] is False


def test_unscored_fields_are_absent_and_none_scene_fails_json():
    s = score(normalize({"people": 3}), {"people": [2, 4], "pets": None, "rooms": None, "objects": [], "activity": None})
    assert s["people_ok"] and "pets_ok" not in s and "room_ok" not in s and "activity_ok" not in s
    assert score(None, LABEL) == {"json_ok": False}


def test_summarize_rates():
    rows = [{"json_ok": True, "people_ok": True, "seconds": 2.0, "objects_hit": 1, "objects_total": 2},
            {"json_ok": True, "people_ok": False, "seconds": 4.0},
            {"json_ok": False, "seconds": 9.0}]
    s = summarize(rows)
    assert s["json_ok"] == "2/3" and s["people_ok"] == "1/2" and s["objects"] == "1/2"
    assert s["p50_s"] == 4.0 and s["p95_s"] == 9.0 and s["pets_ok"] is None


def test_degrade_variants():
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), (200, 100, 50)).save(buf, format="JPEG")
    for v in ("dim", "night"):
        with Image.open(io.BytesIO(degrade(buf.getvalue(), v))) as im:
            assert im.size == (64, 48)
            r, g, b = im.convert("RGB").getpixel((32, 24))
            assert r < 200
            if v == "night":
                assert abs(r - g) < 25 and abs(g - b) < 25  # grayscale-ish
