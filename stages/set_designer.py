"""
stages/set_designer.py — Set Designer pipeline stage.

Designs a coherent, minimal list of distinct SETS per chapter so the
cinematographer can anchor every shot to a shared location. Without this
stage, the cinematographer invents settings shot-by-shot and the world bible's
prime state (e.g. "Hanging Gardens of Babylon") tends to bleed into every
shot's storyboard_prompt — producing a chapter where every frame looks like
the same garden.

Runs between screenplay_review and cinematographer. Reference images per set
are NOT auto-generated here — the user generates them on-demand from the
Sets page (matches the character reference flow).
"""

import re
from datetime import datetime

from apis.claude_client import ClaudeClient
from stages.pipeline import PipelineStage


class SetDesignerStage(PipelineStage):
    """Design reusable sets for a chapter.

    Output: ``chapters/{ch}/sets.json`` with a ``sets`` array. Each set has
    ``set_id`` (snake_case), ``name``, ``type``, ``description``, ``lighting``,
    ``palette``, ``architecture``, ``props_present``, ``scene_refs``, and an
    ``assets.reference_image`` slot (null until generated from the UI).
    """

    SCENE_HEADING_RE = re.compile(r'^\s*(?:\*\*)?(INT\.|EXT\.)\s+([^\n*]+?)(?:\*\*)?\s*$', re.MULTILINE)

    def run(self, chapter_id: str, dry_run: bool = False,
            force: bool = False, progress_callback=None) -> dict:
        def _progress(pct, msg, cost=0.0):
            if progress_callback:
                progress_callback(pct, msg, cost)

        print(f"\n{'-'*55}")
        print(f"  STAGE: Set Designer — {chapter_id}")
        print(f"{'-'*55}")

        chapter = self.project.load_chapter(chapter_id)
        world_bible = self.project.load_world_bible()
        _progress(5, "Context loaded")

        screenplay_path = self.project._path("chapters", chapter_id, "screenplay.md")
        if not screenplay_path.exists():
            raise FileNotFoundError(
                f"Screenplay not found: {screenplay_path}. "
                f"Run the screenplay stage first."
            )
        screenplay_text = screenplay_path.read_text(encoding="utf-8")

        # Skip if sets already exist and not forced. This keeps the stage
        # idempotent — you can re-run it to make sure it's complete without
        # spending Claude credits or clobbering hand-edited sets.
        existing = self.project.load_sets(chapter_id).get("sets", [])
        if existing and not force:
            print(f"  [SKIP] {len(existing)} sets already exist for {chapter_id}.")
            print(f"  Re-run with --force to redesign from scratch.")
            _progress(100, f"Skipped: {len(existing)} sets already exist")
            return {
                "status": "skipped",
                "set_count": len(existing),
                "reason": "sets_exist",
            }

        # Parse INT./EXT. scene headings as seed candidates for Claude.
        # The screenplay sometimes wraps headings in **bold** — strip that.
        scene_headings = []
        for match in self.SCENE_HEADING_RE.finditer(screenplay_text):
            kind = match.group(1).strip()
            label = match.group(2).strip().rstrip("*").strip()
            if label:
                scene_headings.append(f"{kind} {label}")
        # Dedupe while preserving order
        seen = set()
        scene_headings = [h for h in scene_headings if not (h in seen or seen.add(h))]

        if scene_headings:
            print(f"  Seed scene headings ({len(scene_headings)}):")
            for h in scene_headings[:8]:
                print(f"    - {h}")
            if len(scene_headings) > 8:
                print(f"    ... ({len(scene_headings) - 8} more)")
        else:
            print(f"  [INFO] No INT./EXT. headings found in screenplay — "
                  f"Claude will infer sets from content")

        _progress(15, "Estimating cost")
        # Sets are a single Claude call; bigger input than output
        estimated = self.costs.estimate_claude(input_tokens=8000, output_tokens=2000)
        print(f"  Estimated cost: ${estimated:.4f}")

        if dry_run:
            print(f"  DRY RUN — no API calls")
            _progress(100, f"Dry run: ~${estimated:.4f}", estimated)
            return {
                "status": "dry_run",
                "estimated_cost": estimated,
                "scene_heading_count": len(scene_headings),
            }

        self.costs.check_api_allowed("claude")
        self.costs.check_budget("claude", estimated)

        _progress(30, "Designing sets with Claude")
        with ClaudeClient() as claude:
            result = claude.design_sets(
                screenplay_text=screenplay_text,
                world_bible=world_bible,
                scene_headings=scene_headings,
                chapter_title=chapter.get("title", chapter_id),
            )

        cost = result.pop("_cost_usd", estimated)
        self.costs.record(
            "claude", cost, "set_designer",
            f"Design sets for {chapter_id}",
            entity_id=chapter_id,
        )

        sets = result.get("sets", [])
        if not sets:
            print(f"  [WARN] Claude returned no sets. Check screenplay content.")
            _progress(100, "No sets returned")
            return {"status": "empty", "cost": cost}

        # Normalize set_ids and ensure every set has the required fields.
        # We're defensive here because Claude sometimes drops the snake_case
        # convention or returns set_ids without the "set_" prefix.
        normalized = []
        for s in sets:
            sid = (s.get("set_id") or "").strip().lower()
            if not sid or sid == "set_":
                # Slugify from name as fallback
                name = (s.get("name") or "unnamed").lower()
                sid = "set_" + re.sub(r'[^a-z0-9]+', '_', name).strip('_')
            elif not sid.startswith("set_"):
                sid = "set_" + sid
            # Sanitize: strip non-alphanumeric/underscore
            sid = re.sub(r'[^a-z0-9_]', '_', sid)
            sid = re.sub(r'_+', '_', sid).strip('_')
            if not sid.startswith("set_"):
                sid = "set_" + sid

            s["set_id"] = sid
            s.setdefault("name", sid.replace("set_", "").replace("_", " ").title())
            s.setdefault("type", "interior")
            s.setdefault("description", "")
            s.setdefault("lighting", "")
            s.setdefault("palette", [])
            s.setdefault("architecture", "")
            s.setdefault("props_present", [])
            s.setdefault("scene_refs", [])
            s.setdefault("assets", {})
            s["assets"].setdefault("reference_image", None)
            normalized.append(s)

        # Dedupe by set_id (keep first occurrence)
        seen_ids = set()
        deduped = []
        for s in normalized:
            if s["set_id"] in seen_ids:
                print(f"  [WARN] Duplicate set_id '{s['set_id']}' — dropping duplicate")
                continue
            seen_ids.add(s["set_id"])
            deduped.append(s)

        _progress(85, "Saving sets.json")
        self.project.save_sets(chapter_id, {
            "$schema": "babylon-studio/schemas/sets/v1",
            "chapter_id": chapter_id,
            "generated_at": datetime.now().isoformat(),
            "world_version": self.project.get_world_version(),
            "sets": deduped,
        })

        # Print summary
        print(f"\n  [OK] Designed {len(deduped)} sets:")
        for s in deduped:
            print(f"    - {s['set_id']:<40} {s.get('type', ''):<10} {s.get('name', '')}")

        self._git_commit(
            "set_designer", chapter_id,
            f"set_designer: {chapter_id} — {len(deduped)} sets designed",
        )

        self.project.set_pipeline_stage("set_designer")
        print(f"\n  Total cost: ${cost:.4f}")
        print(f"  Next: review sets in /sets, then approve gate "
              f"'sets_to_cinematographer' before running cinematographer.")
        _progress(100, f"Set designer complete: {len(deduped)} sets")
        return {
            "status": "complete",
            "set_count": len(deduped),
            "cost": cost,
            "set_ids": [s["set_id"] for s in deduped],
        }
