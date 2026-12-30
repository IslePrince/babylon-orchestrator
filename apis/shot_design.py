"""
apis/shot_design.py
Story-first shot design for the cinematographer pass.

Method: contactswipe-marketing talks/shotlist (SKILL.md, SCENE-CHECK.md,
INTENTS.md). Decide what the scene is doing, then why each shot exists,
and only then its size, angle and move.

The model never retypes dialogue. The scene is cut into numbered beats and
every spoken beat into numbered pieces (7.1, 7.2 ...); a shot names the
pieces it carries. Code then fills in the exact words, the seconds (from the
recordings) and proves that nothing was dropped or reordered.
"""

import csv
import io
import json
import re

MAX_SHOT_SEC = 10.0      # preview video hard cap (see SESSION_NOTES)
MIN_SHOT_SEC = 1.5
WIDE_TALK_SEC = 2.0      # longest line whose lips may play in a wider frame
WORDS_PER_SEC = 2.5      # only used for lines without a recording

SIZES = ["EST", "WS", "MED", "2SHOT", "MCU", "CU", "ECU", "INS"]
ANGLES = ["EL", "HA", "LA", "PROFILE", "3/4", "OTS", "FRENCH", "AERIAL", "POV"]
MOVES = ["STATIC", "PAN", "TILT", "DOLLY_IN", "DOLLY_OUT", "TRUCK", "BOOM",
         "ZOOM", "RACK", "FOLLOW"]
LIP_SYNC_SIZES = {"MCU", "CU", "ECU"}
ANGLE_NEEDS_REASON = {"HA", "LA", "AERIAL", "POV"}
SCENE_CHECK = ["late_in", "early_out", "conflict", "cut_info", "subtext",
               "pacing", "momentum"]

# Vocabulary the rest of the pipeline already understands.
_TO_LEGACY = {
    "EST": ("wide_establishing", "full_shot"),
    "WS": ("wide_establishing", "full_shot"),
    "MED": ("medium", "medium_shot"),
    "2SHOT": ("two_shot", "medium_shot"),
    "MCU": ("medium", "medium_close_up"),
    "CU": ("close_up", "close_up"),
    "ECU": ("close_up", "extreme_close_up"),
    "INS": ("insert", "close_up"),
}

_CUE = re.compile(r"^([A-Z][A-Z\s'.\d]+?)\s*(?:\((?:CONT'?D|V\.O\.|O\.S\.)\))?\s*$")


# ── Screenplay -> beats ───────────────────────────────────────

def _pieces(text: str, max_words: int = 18) -> list:
    """Cut speech at sentence ends, and long sentences at clause breaks."""
    out = []
    for sentence in re.split(r"(?<=[.!?])[\"']?\s+", text.strip()):
        if len(sentence.split()) <= max_words:
            out.append(sentence)
            continue
        buf = ""
        for part in re.split(r"(?<=[,;:])\s+|\s+(?=- )", sentence):
            joined = f"{buf} {part}".strip()
            if buf and len(joined.split()) > max_words:
                out.append(buf)
                buf = part
            else:
                buf = joined
        out.append(buf)
    # No comma to cut at: break before a joining word instead.
    final = []
    for p in filter(str.strip, out):
        while len(p.split()) > max_words + 4:
            words = p.split()
            mid = [i for i in range(6, len(words) - 5) if words[i].lower()
                   in ("that", "and", "which", "but", "until", "for", "to")]
            cut = min(mid, key=lambda i: abs(i - len(words) / 2),
                      default=len(words) // 2)
            final.append(" ".join(words[:cut]))
            p = " ".join(words[cut:])
        final.append(p)
    return final


def parse_beats(scene_text: str) -> list:
    """Every action paragraph is its own beat; every speech is one beat.

    (Merging a run of action paragraphs into one beat is how the wife at the
    door vanished from ch01.)
    """
    text = scene_text.replace("\r", "")
    text = re.split(r"(?m)^\s*(?:FADE OUT\.?|THE END)\s*$", text)[0]
    if re.search(r"(?m)^\s*FADE IN:\s*$", text):
        text = re.split(r"(?m)^\s*FADE IN:\s*$", text, maxsplit=1)[1]
    beats, speaker = [], None
    for para in re.split(r"\n\s*\n", text):
        lines = [ln.strip().strip("*").strip() for ln in para.split("\n")]
        lines = [ln for ln in lines if ln and not ln.startswith(("#", "---"))]
        if not lines:
            continue
        cue = _CUE.match(lines[0])
        if cue and len(lines) > 1 and not lines[0].startswith(("INT", "EXT")):
            name = cue.group(1).strip()
            body = lines[1:]
            direction = ""
            if body[0].startswith("("):
                direction = body.pop(0).strip("()")
            speech = " ".join(body).strip()
            if not speech:
                continue
            speaker = name.lower().replace(" ", "_").replace("'", "")
            beats.append({"type": "dialogue", "speaker": speaker,
                          "direction": direction, "text": speech})
        elif lines[0].startswith(("INT.", "EXT.")):
            beats.append({"type": "place", "text": " ".join(lines)})
        elif not re.match(r"^(CUT TO|DISSOLVE)", lines[0]):
            beats.append({"type": "action", "text": " ".join(lines)})
    for i, b in enumerate(beats, 1):
        b["id"] = i
        if b["type"] == "dialogue":
            b["pieces"] = [{"id": f"{i}.{n}", "text": p}
                           for n, p in enumerate(_pieces(b["text"]), 1)]
    return beats


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _word_starts(text: str, alignment: dict):
    """Start/end second of every spoken word, or None if they don't match."""
    timed = [(tok, w["start"], w["end"]) for w in alignment.get("words", [])
             if w.get("start") is not None
             for tok in _norm(w["word"].replace("'", "")).split()]
    said = _norm(text.replace("'", "")).split()
    return timed if [t[0] for t in timed] == said else None


def time_beats(beats: list, recordings: list, load_alignment=None) -> list:
    """Give each piece its start/end inside its recording.

    load_alignment(recording) returns the word timings saved beside the mp3
    (or None). With them the cuts fall in the real pauses. Without them the
    seconds are shared out by word count, and the manifest's own duration can
    be a word-count guess. Returns the recordings timed by guesswork.
    """
    by_text, guessed = {}, []
    for rec in recordings or []:
        by_text.setdefault(_norm(rec["text"]), rec)
    for b in beats:
        if b["type"] != "dialogue":
            continue
        rec = by_text.get(_norm(b["text"]))
        align = load_alignment(rec) if rec and load_alignment else None
        timed = _word_starts(b["text"], align) if align else None
        if timed:
            cuts, n = [0.0], 0
            for p in b["pieces"][:-1]:
                n += len(_norm(p["text"].replace("'", "")).split())
                quiet_from, voice_at = timed[n - 1][2], timed[n][1]
                cuts.append(max(quiet_from, voice_at - 0.08))
            cuts.append(align["duration_sec"])
        else:
            guessed.append(rec["recording_id"] if rec else f"beat {b['id']}")
            sizes = [len(p["text"].split()) for p in b["pieces"]]
            total = rec["duration_sec"] if rec else sum(sizes) / WORDS_PER_SEC
            cuts = [total * sum(sizes[:k]) / sum(sizes)
                    for k in range(len(sizes) + 1)]
        for p, a, z in zip(b["pieces"], cuts, cuts[1:]):
            p.update(start=round(a, 3), end=round(z, 3), recording=rec)
    return guessed


def format_beats(beats: list) -> str:
    out = []
    for b in beats:
        if b["type"] == "place":
            out.append(f"{b['id']}. [PLACE] {b['text']}")
        elif b["type"] == "action":
            out.append(f"{b['id']}. [ACTION] {b['text']}")
        else:
            how = f" ({b['direction']})" if b["direction"] else ""
            out.append(f"{b['id']}. [SPEECH] {b['speaker']}{how}")
            out += [f"     {p['id']} [{p['end'] - p['start']:.1f}s] {p['text']}"
                    for p in b["pieces"]]
    return "\n".join(out)


# ── Prompt ────────────────────────────────────────────────────

SYSTEM = f"""You are a film director making the shot list for one scene. Work story first, camera second.

HOW TO WORK
1. Decide what the scene is doing: what it is about and what changes between its first and last moment. That is `intent`.
2. Check the scene (`scene_check`), one honest sentence each:
   late_in: could we enter later? early_out: could we leave before everything is settled? conflict: who wants what and what is in the way?
   cut_info: what is explained that we could see or infer? subtext: what is each person really saying? pacing: where does it drag or rush? momentum: what is different at the end?
   The dialogue is already recorded and stays word for word, so answer weak spots with pictures. Put wording cuts worth raising in `script_notes`.
3. For each beat, decide what the audience should learn, feel, expect or wrongly assume. That is the shot's `why`.
4. Only then choose size, angle and move. A shot whose only reason is variety or looks does not belong in the list.

CHOOSING
- Hold a shot while the thought is the same. Cut or change size when the thought, the power or the feeling changes. Build towards the tightest shot and save it for the line that turns the scene.
- A listener's face is often the better picture: show who the words land on. The voice carries on over it.
- When the words describe something we can see (people passing, an idle workshop, a face in a doorway), look at it instead of at the speaker.
- First sight of a person says something about them. Say what in `reveal_says`.
- Eye level is the default and means equals. High or low needs a story reason in `angle_why`.
- Keep people out of sight until they matter. Let images return changed: the last image should answer the first.
- Move the camera when something in the scene causes it. Otherwise hold still.
- `director_notes`, when present, are decisions already made. Follow them over anything above except the limits below.
- `link` says what carries us over the cut from the previous shot: a look, a sound, a gesture, an object, a contrast.
- For first appearances, high or low angles and the scene's big moments, `rejected` names a tempting shot and the wrong story it would tell. Otherwise leave it empty.

LIMITS OF OUR PRODUCTION
- `speech` lists the speech pieces heard during the shot. Every piece in the scene is used exactly once, in order. Pieces from one speech can run across several shots.
- A shot lasts as long as its speech; at most {MAX_SHOT_SEC:.0f} seconds. For a shot without speech, set `silent_seconds` ({MIN_SHOT_SEC}-6). With speech, set it to 0.
- `mouth_visible` is true only when we see the speaker's lips. Then the size is MCU, CU or ECU, because lip-sync does not read in wider frames; a line under {WIDE_TALK_SEC:.0f} seconds is the exception. Only one person's lips can be synced per shot, so do not put two speakers in one shot if either mouth is visible.
- Wider frames can carry speech when the speaker is seen from behind, is far off, or is out of frame.
- Stay on one side of the line between two people who are talking.
- No titles, captions or lettering in any picture.
- `beats` lists every beat the shot shows or carries. Every ACTION and SPEECH beat is in a shot or in `left_out` with a reason.

FIELDS
- size: EST (sets the place), WS (full figures), MED (waist up), 2SHOT, MCU (chest up), CU, ECU, INS (a detail)
- angle: EL (eye level), HA (high), LA (low), PROFILE, 3/4, OTS (over a shoulder), FRENCH (from behind two people side by side), AERIAL, POV
- characters_in_frame: only ids from CAST. Describe anyone else in storyboard_prompt.
- storyboard_prompt: the action, blocking and mood for an image model, using cast names. No looks, clothing, architecture or lighting; those are added later.
- last_image: only on the final shot."""


def schema(set_ids: list) -> dict:
    s = {"type": "string"}
    shot = {
        "label": s,
        "beats": {"type": "array", "items": {"type": "integer"}},
        "speech": {"type": "array", "items": s},
        "why": s,
        "size": {"type": "string", "enum": SIZES},
        "angle": {"type": "string", "enum": ANGLES},
        "angle_why": s,
        "move": {"type": "string", "enum": MOVES},
        "lens_mm": {"type": "integer"},
        "silent_seconds": {"type": "number"},
        "mouth_visible": {"type": "boolean"},
        "characters_in_frame": {"type": "array", "items": s},
        "set_id": {"type": "string", "enum": set_ids} if set_ids else s,
        "blocking": s,
        "storyboard_prompt": s,
        "link": s,
        "reveal_says": s,
        "rejected": s,
        "last_image": s,
    }

    def obj(props):
        return {"type": "object", "properties": props,
                "required": list(props), "additionalProperties": False}
    return obj({
        "intent": s,
        "scene_check": obj({k: s for k in SCENE_CHECK}),
        "script_notes": {"type": "array", "items": s},
        "left_out": {"type": "array", "items": obj(
            {"beat": {"type": "integer"}, "reason": s})},
        "shots": {"type": "array", "items": obj(shot)},
    })


def edits_schema(set_ids: list) -> dict:
    """Corrections to a finished list: swap a run of shots for new ones."""
    full = schema(set_ids)["properties"]
    edit = {"type": "object",
            "properties": {"first": {"type": "integer"},
                           "last": {"type": "integer"},
                           "shots": full["shots"]},
            "required": ["first", "last", "shots"],
            "additionalProperties": False}
    return {"type": "object",
            "properties": {"edits": {"type": "array", "items": edit},
                           "left_out": full["left_out"]},
            "required": ["edits", "left_out"], "additionalProperties": False}


def apply_edits(plan: dict, fix: dict) -> dict:
    shots = list(plan["shots"])
    for e in sorted(fix["edits"], key=lambda e: e["first"], reverse=True):
        shots[e["first"] - 1:max(e["last"], e["first"] - 1)] = e["shots"]
    return {**plan, "shots": shots, "left_out": fix["left_out"]}


def user_prompt(beats: list, cast: dict, sets: list, world: dict,
                notes: str = "") -> str:
    cast_lines = "\n".join(
        f"- {cid}: {c.get('display_name', cid)}" for cid, c in cast.items())
    set_lines = "\n".join(
        f"- {x['set_id']}: {x.get('name', '')}. {x.get('description', '')}"
        for x in sets) or "- none designed yet; use an empty set_id"
    speech = sum(b["pieces"][-1]["end"] for b in beats
                 if b["type"] == "dialogue")
    asked = (f"\n<director_notes>\n{notes.strip()}\n</director_notes>\n"
             if notes.strip() else "")
    return f"""<scene>
{format_beats(beats)}
</scene>

<cast>
{cast_lines}
</cast>

<sets>
{set_lines}
</sets>

<world>
{json.dumps(world, ensure_ascii=False)}
</world>
{asked}
Recorded speech in this scene: {speech:.0f} seconds. Make the shot list."""


# ── The Claude call ───────────────────────────────────────────

MODEL = "claude-opus-5-6"
PRICE_IN, PRICE_OUT = 4.00, 20.00      # USD per million tokens


def estimate_cost(beats: list) -> float:
    pieces = sum(len(b.get("pieces", [])) for b in beats)
    return round(0.05 + pieces * 400 / 1e6 * PRICE_OUT, 2)


def _ask(client, user: str, fmt: dict, system: str = SYSTEM) -> tuple:
    with client.messages.stream(
        model=MODEL, max_tokens=64000, system=system,
        messages=[{"role": "user", "content": user}],
        output_config={"effort": "medium",
                       "format": {"type": "json_schema", "schema": fmt}},
    ) as stream:
        r = stream.get_final_message()
    cost = (r.usage.input_tokens * PRICE_IN
            + r.usage.output_tokens * PRICE_OUT) / 1e6
    if r.stop_reason != "end_turn":
        raise RuntimeError(f"Shot design stopped early: {r.stop_reason} "
                           f"(this call cost ${cost:.3f})")
    text = next(b.text for b in r.content if b.type == "text")
    return json.loads(text), cost


def design_scene(client, beats: list, cast: dict, sets: list, world: dict,
                 on_cost=None, max_fixes: int = 3, notes: str = "") -> dict:
    """Plan a scene, then have the model correct whatever check() finds.

    on_cost(usd, what) is called after every paid call. The returned plan
    carries `problems`: whatever is still wrong after the last correction.
    """
    missing = {b["speaker"] for b in beats if b.get("speaker")} - set(cast)
    if missing:
        raise ValueError(f"Speakers missing from the cast: {sorted(missing)}")
    set_ids = [x["set_id"] for x in sets]
    brief = user_prompt(beats, cast, sets, world, notes)
    plan, cost = _ask(client, brief, schema(set_ids))
    if on_cost:
        on_cost(cost, "plan")
    problems = check(plan, beats, cast)
    for n in range(1, max_fixes + 1):
        if not problems:
            break
        print(f"  [CHECK] {len(problems)} problems, correction {n}")
        numbered = [{"n": i, **s} for i, s in enumerate(plan["shots"], 1)]
        fix, cost = _ask(client, f"""{brief}

<shot_list>
{json.dumps({**plan, "shots": numbered}, ensure_ascii=False)}
</shot_list>

<problems>
{chr(10).join("- " + x for x in problems)}
</problems>

This list is finished except for the problems. Correct them and leave every other shot alone. Each edit replaces shots `first` to `last` (numbers as in the list above) with `shots`; to insert before shot N, use first N and last N-1. When a shot is too long, split it where the thought turns and give each half its own reason. Return the complete left_out list.""",
                         edits_schema(set_ids))
        if on_cost:
            on_cost(cost, f"correction {n}")
        better = apply_edits(plan, fix)
        left = check(better, beats, cast)
        if len(left) >= len(problems):
            print("  [CHECK] no improvement, stopping")
            break
        plan, problems = better, left
    plan["problems"] = problems
    return plan


# ── Check + finish ────────────────────────────────────────────

def check(plan: dict, beats: list, cast: dict) -> list:
    """Problems the model must fix. Empty list = usable."""
    bad = []
    pieces = {p["id"]: (b, p) for b in beats if b["type"] == "dialogue"
              for p in b["pieces"]}
    order = list(pieces)
    used = [x for s in plan["shots"] for x in s["speech"]]
    unknown = [x for x in used if x not in pieces]
    if unknown:
        bad.append(f"speech pieces that do not exist: {unknown}")
    missing = [x for x in order if x not in used]
    if missing:
        bad.append(f"speech pieces never heard: {missing}")
    twice = sorted({x for x in used if used.count(x) > 1})
    if twice:
        bad.append(f"speech pieces used more than once: {twice}")
    if not (unknown or missing or twice) and used != order:
        first = next(i for i, x in enumerate(order) if used[i] != x)
        bad.append(f"speech out of order from {order[first]}")
    left = {x["beat"] for x in plan["left_out"] if x["reason"].strip()}
    shown = {b for s in plan["shots"] for b in s["beats"]}
    for b in beats:
        if b["type"] == "action" and b["id"] not in shown | left:
            bad.append(f"beat {b['id']} is in no shot and not in left_out: "
                       f"{b['text'][:70]}")
    seen = set()
    for n, s in enumerate(plan["shots"], 1):
        at = f"shot {n} ({s['label']})"
        mine = [pieces[x] for x in s["speech"] if x in pieces]
        secs = sum(p["end"] - p["start"] for _, p in mine)
        speakers = {b["speaker"] for b, _ in mine}
        if len(s["why"].split()) < 5:
            bad.append(f"{at}: `why` says too little")
        if not mine and not MIN_SHOT_SEC <= s["silent_seconds"] <= 6:
            bad.append(f"{at}: no speech, so silent_seconds must be "
                       f"{MIN_SHOT_SEC}-6")
        if secs > MAX_SHOT_SEC:
            bad.append(f"{at}: {secs:.1f}s of speech; the limit is "
                       f"{MAX_SHOT_SEC:.0f}s")
        if s["mouth_visible"] and mine:
            if len(speakers) > 1:
                bad.append(f"{at}: two speakers with a visible mouth")
            if s["size"] not in LIP_SYNC_SIZES and secs > WIDE_TALK_SEC:
                bad.append(f"{at}: {secs:.1f}s of visible talking in "
                           f"{s['size']}; use MCU or closer, or hide the mouth")
            if not speakers & set(s["characters_in_frame"]):
                bad.append(f"{at}: mouth_visible but the speaker is not in "
                           f"characters_in_frame")
        if s["angle"] in ANGLE_NEEDS_REASON and not s["angle_why"].strip():
            bad.append(f"{at}: {s['angle']} without angle_why")
        for cid in s["characters_in_frame"]:
            if cid not in cast:
                bad.append(f"{at}: '{cid}' is not a cast id")
            elif cid not in seen and not s["reveal_says"].strip():
                bad.append(f"{at}: first sight of {cid} without reveal_says")
            seen.add(cid)
    if plan["shots"] and not plan["shots"][-1]["last_image"].strip():
        bad.append("final shot has no last_image")
    return bad


def finish(plan: dict, beats: list) -> list:
    """Turn the plan's shots into the dicts the pipeline saves."""
    pieces = {p["id"]: (b, p) for b in beats if b["type"] == "dialogue"
              for p in b["pieces"]}
    out = []
    for n, s in enumerate(plan["shots"], 1):
        mine = [pieces[x] for x in s["speech"] if x in pieces]
        runs = []            # neighbouring pieces of one speech = one slice
        for b, p in mine:
            if runs and runs[-1]["beat"] == b["id"]:
                runs[-1]["text"] += " " + p["text"]
                runs[-1]["end"] = p["end"]
            else:
                runs.append({"beat": b["id"], "speaker": b["speaker"],
                             "text": p["text"], "start": p["start"],
                             "end": p["end"], "rec": p.get("recording")})
        secs = sum(r["end"] - r["start"] for r in runs) or s["silent_seconds"]
        shot_type, framing = _TO_LEGACY[s["size"]]
        if s["angle"] == "OTS":
            shot_type = "over_shoulder"
        elif s["angle"] == "POV":
            shot_type = "pov"
        out.append({
            "shot_number": n,
            "label": s["label"],
            "shot_type": shot_type,
            "framing": framing,
            "lens_mm_equiv": s["lens_mm"],
            "duration_sec": round(secs, 2),
            "set_id": s["set_id"] or None,
            "camera_movement": {"type": s["move"].lower()},
            "characters_in_frame": s["characters_in_frame"],
            "dialogue_lines_covered": [r["text"] for r in runs],
            "composition_notes": s["blocking"],
            "storyboard_prompt": s["storyboard_prompt"],
            "audio_slices": [{
                "recording_id": r["rec"]["recording_id"],
                "character_id": r["rec"]["character_id"],
                "audio_ref": r["rec"]["audio_ref"],
                "text": r["text"],
                "start_time_sec": r["start"],
                "end_time_sec": r["end"],
            } for r in runs if r["rec"]],
            "story": {k: s[k] for k in (
                "why", "size", "angle", "angle_why", "move", "link",
                "reveal_says", "rejected", "last_image", "beats", "speech",
                "mouth_visible")},
        })
    return out


# ── Composition ───────────────────────────────────────────────
# Second pass, after the shots exist: what is in the frame and where.
# Method: contactswipe-marketing talks/shotlist/COMPOSITION.md.

PLACES = ["LEFT_THIRD", "RIGHT_THIRD", "CENTRE", "FILL", "EDGE", "DIAGONAL"]
TOOLS = ["CLEAN", "LINES", "CHAOS", "EMPTY_SPACE", "HEADROOM", "SHORT_SIDE",
         "SYMMETRY", "OFF_BALANCE", "FRAME", "FOREGROUND", "DEPTH", "FOCUS",
         "COLOUR", "LIT", "SILHOUETTE"]
RULE_BREAKERS = {"CENTRE", "EDGE", "CHAOS", "HEADROOM", "SHORT_SIDE",
                 "OFF_BALANCE"}

COMPOSE_SYSTEM = """You are the cinematographer. The shot list is finished: story, order, words, size and angle are fixed. Compose every frame: what is in it, where, and what the empty part means.

FOR EACH SHOT, IN THIS ORDER
- focal: the one thing the eye lands on first. A person's eyes, a purse, a gap in a crowd.
- place: LEFT_THIRD, RIGHT_THIRD, CENTRE (authority, verdict, plain truth), FILL, EDGE (pushed out, cut off), DIAGONAL (two points balanced).
- tools: one or two that pull the eye there. CLEAN (all else removed or blurred), LINES (walls, beams, streets lead to it), CHAOS (tangled lines), EMPTY_SPACE (alone, small), HEADROOM (far too much above: insignificant), SHORT_SIDE (face close to the edge it looks at, empty behind: trapped), SYMMETRY (order, equals), OFF_BALANCE (unease), FRAME (door, posts, bodies around it: held in, watched), FOREGROUND (something soft near the camera), DEPTH (story at two distances), FOCUS (sharp against soft), COLOUR (the only thing of its colour), LIT (bright on dark), SILHOUETTE (dark on bright).
- layers: foreground / middle / background, using things that are really on the set or in the scene. Say what is directly behind the head.
- light: what is brightest and what is dark. The brightest patch should be the focal point or a plain field behind its outline, never an empty wall or door beside it.
- compose_why: what this frame makes us feel that a plain one would not. Required for CENTRE, EDGE, CHAOS, HEADROOM, SHORT_SIDE and OFF_BALANCE; otherwise one short clause.
- picture: 40-80 words an image model can follow. Positions in the picture ("his head in the left third, the right half empty dark workshop"), size of the face as a fraction of the frame height, the soft foreground object and its corner, what is behind and how far away, what is bright and what is dark. No film theory words, no clothing or faces: those come from the portraits.
- setup: a short name for the camera position, such as B1, K2, W1.

TALKING SHOTS
Choose by what the person feels at that moment:
at ease: open space ahead, far soft background, something soft in the near corner. Performing: looser, hands visible, brightest busiest background. Ashamed or cornered: little room ahead, emptiness behind, or a dark post closing the side they face. Small: eyes low, empty wall or sky pressing above. Alone with a thought: face lit, the rest falls dark. Watched: seen past something soft. Plain truth: centred, still, clean; once or twice in the scene. Realising: the same set-up as before, tighter, background gone quiet. Joined: the other's shoulder or hand stays in the edge. Free: first open sky or far distance behind that face.

ACROSS THE SCENE
- Same feeling, same setup. New setup only when the thought or the feeling turns. A setup keeps its size, place and set.
- Let the frames travel with the story from first to last. Save centre, black and filled frames for the turn.
- Shots that echo each other (dream and waking, empty purse and full, the closing image) share place and tools; name the earlier shot in `matches`, otherwise 0.
- People keep their side of the screen, as given in the blocking.

LIMITS
- Where the mouth is visible: face at least one sixth of the frame height, mouth lit and uncovered, no SILHOUETTE.
- Size and angle stay as listed. Compose inside them.
- No lettering anywhere."""


def compose_schema() -> dict:
    s = {"type": "string"}
    f = {"n": {"type": "integer"}, "setup": s, "focal": s,
         "place": {"type": "string", "enum": PLACES},
         "tools": {"type": "array",
                   "items": {"type": "string", "enum": TOOLS}},
         "layers": s, "light": s, "compose_why": s, "picture": s,
         "matches": {"type": "integer"}}
    return {"type": "object", "required": ["travel", "frames"],
            "additionalProperties": False,
            "properties": {"travel": s, "frames": {
                "type": "array",
                "items": {"type": "object", "properties": f,
                          "required": list(f),
                          "additionalProperties": False}}}}


def check_frames(frames: list, shots: list) -> list:
    """Problems in a composition pass. shots are finished shots."""
    bad = []
    want = [s["shot_number"] for s in shots]
    got = [f["n"] for f in frames]
    if sorted(got) != sorted(want):
        bad.append(f"frames missing for shots {sorted(set(want) - set(got))}, "
                   f"unknown or repeated {sorted(n for n in set(got) if n not in want or got.count(n) > 1)}")
    by_n = {f["n"]: f for f in frames}
    setups = {}
    for s in shots:
        f = by_n.get(s["shot_number"])
        if not f:
            continue
        at, st = f"shot {f['n']} ({s['label']})", s["story"]
        for k in ("setup", "focal", "layers", "light", "picture"):
            if not f[k].strip():
                bad.append(f"{at}: `{k}` is empty")
        if not 1 <= len(f["tools"]) <= 2:
            bad.append(f"{at}: {len(f['tools'])} tools; use one or two")
        broken = RULE_BREAKERS & {f["place"], *f["tools"]}
        if broken and len(f["compose_why"].split()) < 5:
            bad.append(f"{at}: {', '.join(sorted(broken))} without a real "
                       f"compose_why")
        if st["mouth_visible"] and "SILHOUETTE" in f["tools"]:
            bad.append(f"{at}: silhouette while the mouth is visible")
        m = by_n.get(f["matches"])
        if f["matches"] and (not m or f["matches"] == f["n"]):
            bad.append(f"{at}: matches shot {f['matches']}, which is not "
                       f"another shot")
        elif m and (m["place"], set(m["tools"])) != (f["place"],
                                                     set(f["tools"])):
            bad.append(f"{at}: matches shot {f['matches']} but place or tools "
                       f"differ")
        key = (st["size"], f["place"], s["set_id"])
        first = setups.setdefault(f["setup"], (f["n"], key))
        if first[1] != key:
            bad.append(f"{at}: setup {f['setup']} was {first[1]} in shot "
                       f"{first[0]}, now {key}; same setup means same size, "
                       f"place and set")
    return bad


def compose_scene(client, plan: dict, sets: list, on_cost=None,
                  notes: str = "", max_fixes: int = 2) -> list:
    """Add story.compose to every finished shot. Returns open problems."""
    shots = plan["shots"]
    rows = [{"n": s["shot_number"], "label": s["label"], "set": s["set_id"],
             "seconds": s["duration_sec"], "lens_mm": s["lens_mm_equiv"],
             **{k: s["story"][k] for k in ("size", "angle", "move", "why",
                                           "angle_why", "link",
                                           "mouth_visible")},
             "people": s["characters_in_frame"],
             "blocking": s["composition_notes"],
             "action": s["storyboard_prompt"],
             "heard": " ".join(s["dialogue_lines_covered"])} for s in shots]
    brief = f"""<scene_intent>
{plan['intent']}
</scene_intent>

<sets>
{json.dumps([{k: x.get(k) for k in ('set_id', 'description', 'lighting', 'architecture', 'props_present')} for x in sets], ensure_ascii=False)}
</sets>

<director_notes>
{notes.strip() or 'none'}
</director_notes>

<shots>
{chr(10).join(json.dumps(r, ensure_ascii=False) for r in rows)}
</shots>

Compose all {len(shots)} shots. In `travel`, say in two sentences how the frames change from the first shot to the last."""
    out, cost = _ask(client, brief, compose_schema(), COMPOSE_SYSTEM)
    if on_cost:
        on_cost(cost, "composition")
    frames, bad = out["frames"], check_frames(out["frames"], shots)
    for n in range(1, max_fixes + 1):
        if not bad:
            break
        print(f"  [CHECK] {len(bad)} composition problems, correction {n}")
        fix, cost = _ask(client, f"""{brief}

<composed>
{json.dumps(frames, ensure_ascii=False)}
</composed>

<problems>
{chr(10).join("- " + x for x in bad)}
</problems>

Everything else is finished. Return only the frames that must change to clear these problems.""",
                         compose_schema(), COMPOSE_SYSTEM)
        if on_cost:
            on_cost(cost, f"composition correction {n}")
        merged = {f["n"]: f for f in frames}
        merged.update({f["n"]: f for f in fix["frames"]})
        better = list(merged.values())
        left = check_frames(better, shots)
        if len(left) >= len(bad):
            print("  [CHECK] no improvement, stopping")
            break
        frames, bad = better, left
    by_n = {f["n"]: f for f in frames}
    for s in shots:
        f = by_n.get(s["shot_number"])
        if f:
            s["story"]["compose"] = {k: v for k, v in f.items() if k != "n"}
    plan["travel"] = out["travel"]
    return bad


# ── Readable exports ──────────────────────────────────────────

def _composed(story: dict) -> str:
    c = story.get("compose")
    if not c:
        return ""
    return (f"[{c['setup']}] {c['focal']}. {c['place']}, "
            f"{' + '.join(c['tools'])}. {c['layers']} Light: {c['light']} "
            f"{c['compose_why']}").strip()


def _notes(story: dict) -> str:
    return "; ".join(f"{name}: {story[k]}" for k, name in (
        ("link", "Link"), ("angle_why", "Angle"), ("reveal_says", "Reveal"),
        ("rejected", "Not"), ("last_image", "Ends on")) if story.get(k))


def to_markdown(plan: dict, title: str) -> str:
    def cell(v):
        return str(v).replace("|", "/").replace("\n", " ")
    total = sum(s["duration_sec"] for s in plan["shots"])
    L = [f"# Shot list: {title}", "",
         f"**What the scene is doing:** {plan['intent']}", "",
         f"{len(plan['shots'])} shots, {int(total // 60)}:{int(total % 60):02d}.",
         *(["", f"**How the frames travel:** {plan['travel']}"]
           if plan.get("travel") else []),
         "", "## Scene check", ""]
    L += [f"- **{k}**: {v}" for k, v in plan["scene_check"].items()]
    if plan["script_notes"]:
        L += ["", "**Wording worth raising:**"]
        L += [f"- {x}" for x in plan["script_notes"]]
    L += ["", "## Shots", "",
          "| # | At | Frame | What we see | Composition | We hear | Why | Notes |",
          "|---|---|---|---|---|---|---|---|"]
    t = 0.0
    for s in plan["shots"]:
        st = s["story"]
        L.append("| " + " | ".join(cell(x) for x in (
            s["shot_number"],
            f"{int(t // 60)}:{int(t % 60):02d} ({s['duration_sec']:.1f}s)",
            f"{st['size']} {st['angle']} {st['move']}",
            s["storyboard_prompt"], _composed(st),
            " / ".join(s["dialogue_lines_covered"]), st["why"], _notes(st))) + " |")
        t += s["duration_sec"]
    if plan["left_out"]:
        L += ["", "**Left out on purpose:**"]
        L += [f"- beat {x['beat']}: {x['reason']}" for x in plan["left_out"]]
    if plan.get("problems"):
        L += ["", "**Still to fix:**"] + [f"- {x}" for x in plan["problems"]]
    return "\n".join(L) + "\n"


def to_csv(plan: dict, scene: str) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["Scene #", "Shot #", "Location", "Shot Size", "Angle",
                "Description", "Page #", "Lens", "NOTES", "Why (story)",
                "Move", "Seconds", "Speech", "Composition"])
    for s in plan["shots"]:
        st = s["story"]
        w.writerow([scene, s["shot_number"], s["set_id"], st["size"],
                    st["angle"], s["storyboard_prompt"], "",
                    s["lens_mm_equiv"], _notes(st), st["why"], st["move"],
                    s["duration_sec"], " / ".join(s["dialogue_lines_covered"]),
                    _composed(st)])
    return buf.getvalue()
