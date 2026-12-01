from vestibule.changes import Tracker, canon_activity, canon_location, canon_name, facts
from vestibule.scene import normalize


def S(people=0, acts=(), pets=(), objects=(), food=()):
    return normalize({
        "people": {"count": people, "activities": list(acts)},
        "pets": [{"kind": k, "activity": a} for k, a in pets],
        "objects": [{"name": n, "location": l} for n, l in objects],
        "food": [{"name": f} for f in food],
    })


def kinds(changes):
    return [c.kind for c in changes]


def test_canonicalizers():
    assert canon_name("The Keys") == "keys"
    assert canon_name("mugs") == "mug" and canon_name("glasses") == "glasses" and canon_name("batteries") == "battery"
    assert canon_location("on the kitchen counter next to the sink") == "kitchen counter"
    assert canon_location("On the sofa") == "sofa"
    assert canon_location("coffee table in front of the sofa") == "coffee table"
    assert canon_location("on top of the fridge") == "fridge"
    assert canon_activity("sitting on the sofa reading a book") == "reading"
    assert canon_activity("stirring a pot") == "cooking"
    assert canon_activity("typing on a laptop") == "working"


def test_arrival_needs_confirmation_and_single_frame_flicker_is_ignored():
    t = Tracker(confirm_in=2, confirm_out=3)
    assert t.update(S(0)) == []
    assert t.update(S(1, ["reading"])) == []          # one frame: not yet
    assert t.update(S(0)) == []                        # flicker gone, streak broken
    assert t.update(S(1, ["reading"])) == []
    ch = t.update(S(1, ["reading"]))                   # second consecutive frame: confirmed
    assert kinds(ch) == ["arrived", "activity_started"]
    assert ch[0].after == "1" and ch[1].subject == "reading"


def test_departure_and_count_changes():
    t = Tracker(confirm_in=2, confirm_out=3)
    for _ in range(2):
        t.update(S(1, ["cooking"]))
    t.update(S(2, ["cooking", "talking"]))
    ch = t.update(S(2, ["cooking", "talking"]))
    assert kinds(ch) == ["people_count", "activity_started"]
    assert (ch[0].before, ch[0].after) == ("1", "2")
    t.update(S(0)); ch = t.update(S(0))
    assert kinds(ch) == ["left"]
    assert t.confirmed == {("people", "0")}  # activities ended with the people


def test_object_disappearance_needs_three_misses_and_rephrasing_is_not_a_move():
    t = Tracker(confirm_in=2, confirm_out=3)
    t.update(S(objects=[("keys", "on the kitchen counter")]))
    ch = t.update(S(objects=[("keys", "kitchen counter")]))
    assert kinds(ch) == ["object_appeared"] and ch[0].detail == "kitchen counter"
    # Rephrased location: same place, no event.
    assert t.update(S(objects=[("keys", "on the counter")])) == []
    assert t.update(S(objects=[("keys", "counter by the fruit bowl")])) == []
    # Missing for 2 frames (model flicker): still there.
    assert t.update(S()) == [] and t.update(S()) == []
    assert t.update(S(objects=[("keys", "kitchen counter")])) == []
    # Really moved: confirmed on the sofa after 2 frames -> one clean move event.
    assert t.update(S(objects=[("keys", "sofa")])) == []
    ch = t.update(S(objects=[("keys", "sofa")]))
    assert kinds(ch) == ["object_moved"] and (ch[0].before, ch[0].after) == ("kitchen counter", "sofa")
    assert t.update(S(objects=[("keys", "sofa")])) == []


def test_compound_location_rewording_and_slow_move():
    t = Tracker(confirm_in=2, confirm_out=3)
    t.update(S(objects=[("package", "doorstep")])); t.update(S(objects=[("package", "doorstep")]))
    assert t.update(S(objects=[("package", "at the front door step")])) == []
    assert t.update(S(objects=[("package", "front door step")])) == []
    # Keys: old spot already missed twice (model dropouts) when they show up elsewhere.
    t2 = Tracker(confirm_in=2, confirm_out=3)
    t2.update(S(objects=[("keys", "coffee table")])); t2.update(S(objects=[("keys", "coffee table")]))
    t2.update(S()); t2.update(S())
    assert t2.update(S(objects=[("keys", "bookshelf")])) == []  # 3rd miss, but a move is pending
    ch = t2.update(S(objects=[("keys", "bookshelf")]))
    assert [(c.kind, c.before, c.after) for c in ch] == [("object_moved", "coffee table", "bookshelf")]


def test_pets_appear_change_activity_and_leave():
    t = Tracker(confirm_in=2, confirm_out=2)
    t.update(S(pets=[("dog", "sleeping on the rug")]))
    ch = t.update(S(pets=[("dog", "asleep")]))
    assert kinds(ch) == ["pet_appeared"] and ch[0].detail == "sleeping"
    t.update(S(pets=[("dog", "eating from the bowl")]))
    ch = t.update(S(pets=[("dog", "eating")]))
    assert kinds(ch) == ["pet_activity"] and (ch[0].before, ch[0].after) == ("sleeping", "eating")
    t.update(S()); ch = t.update(S())
    assert "pet_left" in kinds(ch)


def test_static_scene_produces_no_changes():
    t = Tracker()
    frame = S(1, ["reading"], objects=[("book", "sofa")])
    changes = [c for _ in range(20) for c in t.update(frame)]
    assert kinds(changes) == ["arrived", "activity_started", "object_appeared"]


def test_facts_shape():
    f = facts(S(1, ["Cooking pasta"], pets=[("cat", "")], objects=[("Phone", "on the desk")], food=["Pasta"]))
    assert ("people", "1") in f and ("activity", "cooking") in f
    assert ("pet", "cat", "") in f and ("object", "phone", "desk") in f and ("food", "pasta") in f


def test_fixtures_never_become_facts_and_locations_keep_first_clause():
    from vestibule.changes import is_fixture
    f = facts(S(objects=[("sofa", "living room"), ("dining chair", "table"), ("table lamp", "side table"),
                         ("keys", "coffee table"), ("TV remote", "sofa"), ("coffee mug", "desk")]))
    assert {x[1] for x in f if x[0] == "object"} == {"keys", "tv remote", "coffee mug"}
    assert is_fixture("Refrigerator") and is_fixture("kitchen cabinet") and is_fixture("table lamp")
    assert not is_fixture("wallet") and not is_fixture("TV remote") and not is_fixture("lamp cord charger")
    assert canon_location("floor edge, person's hands") == "floor edge"
    assert canon_location("dining area and") == "dining area"
    assert canon_location("background kitchen") == "kitchen"


def test_duplicate_pet_or_object_entries_in_one_frame_do_not_flap():
    t = Tracker()
    frame = normalize({"pets": [{"kind": "dog", "activity": "sleeping"}, {"kind": "dog", "activity": "resting"}],
                       "objects": [{"name": "newspaper", "location": "in person's hands"},
                                   {"name": "newspaper", "location": "on floor edge"}]})
    changes = [c for _ in range(12) for c in t.update(frame)]
    assert [(c.kind, c.subject) for c in changes] == [("pet_appeared", "dog"), ("object_appeared", "newspaper")]
    assert changes[1].detail == "person s hands"


def test_live_test_fixes_activity_wording_postures_and_object_wait():
    assert canon_activity("looking at the camera") == "looking"
    assert canon_activity("scrolling on her phone") == "using a phone"
    f = facts(S(1, ["standing", "reading a book"]))
    assert {x[1] for x in f if x[0] == "activity"} == {"reading"}      # posture dropped next to a real activity
    assert canon_activity("preparing food at the island") == "cooking"


def test_postures_and_passing_through_are_not_events():
    """"Someone stopped standing" tells nobody anything: postures, walking and words outside the
    vocabulary never become activities, so they never reach the timeline."""
    for acts in (["standing"], ["sitting on the sofa"], ["walking through"], ["waiting"], ["looking at the camera"]):
        assert not [x for x in facts(S(1, acts)) if x[0] == "activity"], acts
    t = Tracker(confirm_in=2, confirm_out=3)
    seen = []
    for acts in (["standing"], ["standing"], ["sitting"], ["sitting"], ["standing"], ["standing"], ["standing"]):
        seen += t.update(S(1, acts))
    assert kinds(seen) == ["arrived"]
    t = Tracker()                                                       # objects: 6 misses before "gone"
    for _ in range(2):
        t.update(S(objects=[("mug", "desk")]))
    assert all(t.update(S()) == [] for _ in range(5))
    assert [c.kind for c in t.update(S())] == ["object_gone"]
