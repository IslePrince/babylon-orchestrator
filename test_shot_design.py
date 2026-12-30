"""Offline checks for apis/shot_design.py. Run: python test_shot_design.py"""
import copy

from apis import shot_design as sd

SCENE = """# T

FADE IN:

EXT. STREET - DAY

A man waits.

His WIFE looks out of the door.

ANN
(softly)
Come home. The bread is gone.

BOB
I cannot.

FADE OUT.
"""
CAST = {"ann": {}, "bob": {}}


def shot(**kw):
    return {"label": "x", "beats": [], "speech": [], "size": "CU",
            "why": "we learn that he is ashamed", "angle": "EL",
            "angle_why": "", "move": "STATIC", "lens_mm": 50,
            "silent_seconds": 0, "mouth_visible": False,
            "characters_in_frame": [], "set_id": "", "blocking": "",
            "storyboard_prompt": "p", "link": "", "reveal_says": "",
            "rejected": "", "last_image": "", **kw}


beats = sd.parse_beats(SCENE)
assert [b["type"] for b in beats] == ["place", "action", "action",
                                      "dialogue", "dialogue"]
rec = {"recording_id": "r1", "character_id": "ann", "audio_ref": "a.mp3",
       "text": "Come home. The bread is gone.", "duration_sec": 6.0}
sd.time_beats(beats, [rec])
assert [p["id"] for p in beats[3]["pieces"]] == ["4.1", "4.2"]
assert beats[3]["pieces"][-1]["end"] == 6.0

# With word timings the cut falls in the pause, and the real length wins.
exact = sd.parse_beats(SCENE)
words = [("Come", .1, .3), ("home.", .4, .8), ("The", 2.0, 2.1),
         ("bread", 2.2, 2.5), ("is", 2.6, 2.7), ("gone.", 2.8, 3.2)]
left = sd.time_beats(exact, [rec], lambda r: {
    "duration_sec": 3.5,
    "words": [{"word": w, "start": a, "end": z} for w, a, z in words]})
assert [(p["start"], p["end"]) for p in exact[3]["pieces"]] == [
    (0.0, 1.92), (1.92, 3.5)]
assert left == ["beat 5"]

good = {"left_out": [], "shots": [
    shot(beats=[2], silent_seconds=3, size="WS"),
    shot(beats=[3], silent_seconds=2),
    shot(beats=[4], speech=["4.1", "4.2"], mouth_visible=True,
         characters_in_frame=["ann"], reveal_says="tired"),
    shot(beats=[5], speech=["5.1"], last_image="the shut door")]}
assert sd.check(good, beats, CAST) == [], sd.check(good, beats, CAST)


def breaks(expect, change):
    plan = copy.deepcopy(good)
    change(plan["shots"])
    found = sd.check(plan, beats, CAST)
    assert any(expect in f for f in found), (expect, found)


breaks("in no shot", lambda s: s.pop(1))
breaks("never heard", lambda s: s[3].update(speech=[]))
breaks("more than once", lambda s: s[3].update(speech=["4.2", "5.1"]))
breaks("out of order", lambda s: s.insert(2, s.pop(3)))
breaks("do not exist", lambda s: s[3].update(speech=["5.1", "9.9"]))
breaks("visible talking", lambda s: s[2].update(size="MED"))
breaks("not in characters", lambda s: s[2].update(characters_in_frame=["bob"]))
breaks("two speakers", lambda s: (s[2].update(speech=["4.1", "4.2", "5.1"]),
                                  s[3].update(speech=[], silent_seconds=2)))
breaks("without angle_why", lambda s: s[0].update(angle="LA"))
breaks("without reveal_says", lambda s: s[2].update(reveal_says=""))
breaks("not a cast id", lambda s: s[0].update(characters_in_frame=["wife"]))
breaks("says too little", lambda s: s[0].update(why="variety"))
breaks("no last_image", lambda s: s[3].update(last_image=""))

fixed = sd.apply_edits(good, {"left_out": [], "edits": [
    {"first": 2, "last": 1, "shots": [shot(label="new")]},
    {"first": 4, "last": 4, "shots": [shot(label="a"), shot(label="b")]}]})
assert [s["label"] for s in fixed["shots"]] == ["x", "new", "x", "x", "a", "b"]

done = sd.finish(good, beats)
assert done[2]["dialogue_lines_covered"] == ["Come home. The bread is gone."]
assert done[2]["duration_sec"] == 6.0
assert done[2]["audio_slices"][0]["recording_id"] == "r1"
assert done[2]["framing"] == "close_up"
print("shot_design: all checks passed")
try:
    sd.design_scene(None, beats, {}, [], {})
    raise SystemExit("an empty cast must stop before any paid call")
except ValueError as e:
    assert "ann" in str(e)

# A correction that fixes nothing must not be paid for again.
bad = copy.deepcopy(good)
bad["shots"][0]["angle"] = "LA"
bad.update(intent="", scene_check={}, script_notes=[])
calls = []


def fake_ask(client, user, fmt, system=None):
    calls.append(1)
    return (copy.deepcopy(bad) if len(calls) == 1
            else {"edits": [], "left_out": []}), 0.0


sd._ask = fake_ask
plan = sd.design_scene(None, beats, CAST, [], {})
assert len(calls) == 2 and len(plan["problems"]) == 1
print("shot_design: call guards passed")


# Composition pass.
def frame(n, **kw):
    return {"n": n, "setup": f"S{n}", "focal": "eyes", "place": "LEFT_THIRD",
            "tools": ["CLEAN"], "layers": "post, man, street",
            "light": "face", "compose_why": "", "picture": "p",
            "matches": 0, **kw}


def frames_break(expect, *changes):
    fs = [frame(s["shot_number"]) for s in done]
    for i, kw in changes:
        fs[i].update(kw)
    found = sd.check_frames(fs, done)
    assert any(expect in f for f in found), (expect, found)


assert sd.check_frames([frame(s["shot_number"]) for s in done], done) == []
frames_break("frames missing", (0, {"n": 99}))
frames_break("is empty", (0, {"focal": " "}))
frames_break("use one or two", (0, {"tools": []}))
frames_break("without a real", (1, {"place": "CENTRE"}))
frames_break("silhouette", (2, {"tools": ["SILHOUETTE"]}))
frames_break("not another shot", (1, {"matches": 2}))
frames_break("tools differ", (1, {"matches": 1, "tools": ["LIT"]}))
frames_break("same setup means", (1, {"setup": "S1"}))
sent = []


def fake_compose(client, user, fmt, system=None):
    sent.append(system)
    fs = [frame(s["shot_number"]) for s in done]
    if len(sent) == 1:
        fs[0]["tools"] = []
        return {"travel": "t", "frames": fs}, 0.0
    return {"travel": "", "frames": fs[:1]}, 0.0


sd._ask = fake_compose
comp = {"intent": "i", "scene_check": {}, "script_notes": [], "left_out": [],
        "shots": copy.deepcopy(done)}
assert sd.compose_scene(None, comp, []) == []
assert sent == [sd.COMPOSE_SYSTEM] * 2 and comp["travel"] == "t"
assert all(s["story"]["compose"]["focal"] == "eyes" for s in comp["shots"])
assert "[S1] eyes" in sd.to_markdown(comp, "x") and "[S1]" in sd.to_csv(comp, "x")
print("shot_design: composition checks passed")
