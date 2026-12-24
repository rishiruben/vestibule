from vestibule.scene import extract_json, normalize


def test_extract_json_handles_fences_and_chatter():
    assert extract_json('```json\n{"summary": "x"}\n```') == {"summary": "x"}
    assert extract_json('Sure! {"summary": "a } b", "people": 0} hope that helps') == {"summary": "a } b", "people": 0}
    assert extract_json("no json here") is None
    assert extract_json("") is None
    assert extract_json("[1, 2]") is None


def test_extract_json_trailing_commas_never_return_a_fragment():
    # Real LFM3-VL-2B output: trailing comma inside "people". Must parse as the whole scene,
    # not fall back to the first valid nested object (which once scored as an empty room).
    raw = ('{"summary": "A woman reads", "people": {"count": 1, "activities": ["reading"],}, '
           '"pets": [], "objects": [{"name": "newspaper", "location": "hands"}], "room": "unknown"}')
    obj = extract_json(raw)
    assert obj["people"]["count"] == 1 and obj["objects"][0]["name"] == "newspaper"
    assert extract_json('{"broken": [1, 2} {"name": "keys"}') is None


def test_extract_json_repairs_truncated_answer():
    raw = ('{"summary": "A living room", "people": {"count": 0, "activities": []}, "objects": ['
           '{"name": "sofa", "location": "center"}, {"name": "lamp", "location": "corn')
    obj = extract_json(raw)
    assert obj["summary"] == "A living room"
    # Closed at the last complete element: the lamp's name survived, its cut-off location did not.
    assert obj["objects"] == [{"name": "sofa", "location": "center"}, {"name": "lamp"}]


def test_normalize_full_scene():
    s = normalize({
        "summary": "Two people cook while a dog waits.",
        "people": {"count": "2", "activities": ["cooking", "chopping"]},
        "pets": [{"kind": "Puppy", "activity": "waiting", "location": "by the fridge"}],
        "objects": [{"name": "Keys", "location": "counter"}, {"name": "keys", "location": "Counter"}],
        "food": [{"name": "Pasta", "kcal": "450 kcal"}],
        "room": "Kitchen",
        "lighting": "daylight",
    })
    assert s.people.count == 2 and s.present
    assert s.people.activities == ["cooking", "chopping"]
    assert s.pets[0].kind == "dog"
    assert [o.name for o in s.objects] == ["keys"]  # deduped case-insensitively
    assert s.food[0].kcal == 450
    assert s.room == "kitchen"
    assert s.lighting == "bright"


def test_normalize_people_shapes():
    assert normalize({"people": 3}).people.count == 3
    assert normalize({"people": "two adults"}).people.count == 2
    assert normalize({"people": [{"activity": "reading"}, {"activity": "sleeping"}]}).people.count == 2
    assert normalize({"people": {"count": 0, "activities": ["walking"]}}).people.activities == []
    assert normalize({"people": {"activities": ["sitting"]}}).people.count == 1
    assert normalize({"people": {"count": 999}}).people.count == 20
    assert normalize({}).people.count == 0


def test_normalize_rooms_lighting_and_empties():
    assert normalize({"room": "family room"}).room == "living room"
    assert normalize({"room": "spaceship"}).room == "other"
    assert normalize({"room": None}).room == "unknown"
    assert normalize({"lighting": "night vision"}).lighting == "infrared"
    s = normalize({"objects": ["None", "", {"name": "n/a"}, "Phone"], "pets": "cat"})
    assert [o.name for o in s.objects] == ["phone"]
    assert s.pets[0].kind == "cat"


def test_normalize_drops_placeholder_pets():
    # Real LFM3-VL-2B output next to a correctly seen dog.
    s = normalize({"pets": [{"kind": "dog", "activity": "sleeping", "location": "couch"},
                            {"kind": "other", "activity": "not visible", "location": ""},
                            {"kind": "other", "activity": "", "location": ""}]})
    assert [p.kind for p in s.pets] == ["dog"]
    s = normalize({"pets": [{"kind": "rabbit", "activity": "eating hay", "location": "cage"}]})
    assert [p.kind for p in s.pets] == ["other"]  # a real non-dog/cat pet is kept


def test_normalize_garbage_is_safe():
    s = normalize("not a dict")  # type: ignore[arg-type]
    assert s.people.count == 0 and s.objects == [] and s.room == "unknown"
    long = normalize({"summary": "x" * 5000, "objects": [{"name": f"o{i}"} for i in range(100)]})
    assert len(long.summary) == 300 and len(long.objects) == 25


def test_normalize_and_extract_sensitive_topics():
    assert extract_json('{"sensitive": ["children"]}') == {"sensitive": ["children"]}
    assert normalize({"sensitive": ["Baby", "Valuables", "children"]}).sensitive == ["children", "valuables"]
    assert normalize({"sensitive": "medical; weapon, none"}).sensitive == ["health", "valuables"]
    assert normalize({"flags": {"children": True, "valuables": False, "health": True}}).sensitive == ["children", "health"]
    assert normalize({"sensitive": ["none", "", "unknown", 123]}).sensitive == []


def test_a_nameless_animal_beside_a_dog_is_a_placeholder():
    """Seen with Qwen3.5-0.8B: one dog asleep on a couch, and "other", doing nothing, "on the couch"."""
    s = normalize({"pets": [{"kind": "dog", "activity": "sleeping", "location": "on the couch"}, {"kind": "other", "activity": "", "location": "on the couch"}]})
    assert [p.kind for p in s.pets] == ["dog"]
    s = normalize({"pets": [{"kind": "dog", "activity": "sleeping"}, {"kind": "rabbit", "activity": "eating", "location": "on the rug"}]})
    assert [p.kind for p in s.pets] == ["dog", "other"]
    assert [p.kind for p in normalize({"pets": [{"kind": "rabbit", "location": "on the rug"}]}).pets] == ["other"]
