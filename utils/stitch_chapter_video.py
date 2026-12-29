"""
Stitch a chapter into a single vertical slideshow video with dialogue audio.

Each shot becomes a segment:
  - Image:   chapters/<ch>/shots/<shot_id>/storyboard_vertical.png
  - Audio:   first dialogue line from shot.audio.lines[]
             (fallback: silent for 3s if no dialogue)
  - Duration: dialogue line duration OR 3.0 s minimum

Output: projects/<proj>/chapters/<ch>/chapter_preview_vertical.mp4

Usage:
    python3 utils/stitch_chapter_video.py --project <path> --chapter ch01
"""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Optional


def _ffmpeg() -> str:
    # Allow override via env / PATH; default to "ffmpeg"
    exe = shutil.which("ffmpeg") or "ffmpeg"
    return exe


def _run(cmd, log=True):
    if log:
        print(" ", " ".join(str(c) for c in cmd))
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print("FFmpeg failed:")
        print(result.stderr[-2000:])
        raise RuntimeError(f"ffmpeg failed: exit {result.returncode}")
    return result


def _has_audio_stream(mp4_path: str) -> bool:
    """Quick ffprobe check for any audio stream in an mp4."""
    try:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a",
             "-show_entries", "stream=codec_type",
             "-of", "default=nokey=1:noprint_wrappers=1",
             mp4_path],
            capture_output=True, text=True, timeout=30,
        )
        return "audio" in r.stdout
    except Exception:
        return False


def _natural_sort_key(shot_id: str):
    """
    Sort shots by scene index, then shot number, then letter suffix.
    ch01_sc01_sh006 → (1, 6, '')
    ch01_sc01_sh006b → (1, 6, 'b')
    """
    parts = shot_id.split("_")
    try:
        scene_idx = int(parts[1].replace("sc", ""))
    except (ValueError, IndexError):
        scene_idx = 0
    try:
        tail = parts[2].replace("sh", "")
        num = int("".join(ch for ch in tail if ch.isdigit()) or "0")
        suffix = "".join(ch for ch in tail if ch.isalpha())
    except Exception:
        num = 0
        suffix = ""
    return (scene_idx, num, suffix)


def _collect_shots(project_root: Path, chapter_id: str,
                   prefer_preview_video: bool = False) -> list:
    """Return ordered list of shot entries.

    Each entry is a dict with either:
      - "video": path to preview_vertical.mp4 (when prefer_preview_video
        and the file exists and has audio baked in), OR
      - "image" + "audio": still image + audio mp3 (fallback)
    """
    shots_dir = project_root / "chapters" / chapter_id / "shots"
    entries = []
    for shot_dir in shots_dir.iterdir():
        if not shot_dir.is_dir():
            continue
        sj = shot_dir / "shot.json"
        if not sj.exists():
            continue
        try:
            d = json.load(open(sj, encoding="utf-8"))
        except Exception:
            continue

        shot_id = d.get("shot_id", shot_dir.name)
        label = d.get("label", "")
        preview_v = shot_dir / "preview_vertical.mp4"
        image = shot_dir / "storyboard_vertical.png"

        if prefer_preview_video and preview_v.exists() and preview_v.stat().st_size > 10000:
            # Wan-rendered preview already has baked dialogue audio
            entries.append({
                "shot_id": shot_id,
                "label": label,
                "video": preview_v,
                "image": None,
                "audio": None,
                "duration": None,  # ffmpeg will use actual mp4 duration
            })
            continue

        if not image.exists() or image.stat().st_size < 1000:
            continue

        lines = (d.get("audio", {}) or {}).get("lines", []) or []
        audio_path = None
        duration = 3.0
        if lines:
            l = lines[0]
            ref = l.get("audio_ref", "")
            if ref:
                ap = project_root / ref
                if ap.exists():
                    audio_path = ap
                    try:
                        start = float(l.get("start_time_sec", 0.0) or 0.0)
                        end = float(l.get("end_time_sec", 0.0) or 0.0)
                        if end > start:
                            duration = max(end - start, 1.0)
                    except Exception:
                        pass

        entries.append({
            "shot_id": shot_id,
            "label": label,
            "video": None,
            "image": image,
            "audio": audio_path,
            "duration": round(duration, 3),
        })

    entries.sort(key=lambda e: _natural_sort_key(e["shot_id"]))
    return entries


def _build_segment(
    entry: dict, segment_out: Path, width: int, height: int, ffmpeg: str
):
    """Render a single shot's segment as a vertical video with its audio."""
    # Video filter: scale to fit vertical, pad if needed, pix_fmt yuv420p
    vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,"
        f"format=yuv420p,fps=30"
    )

    if entry.get("video"):
        # Transcode the Wan-rendered mp4 into a normalized segment:
        # video at 1080x1920/30fps, audio at aac/44100/stereo/192k.
        # If the source mp4 has no audio, mix in silence so downstream
        # concat-filter sees consistent (v, a) pair per input.
        has_audio = _has_audio_stream(str(entry["video"]))
        if has_audio:
            cmd = [
                ffmpeg, "-y", "-loglevel", "error",
                "-i", str(entry["video"]),
                "-vf", vf,
                "-c:v", "libx264", "-preset", "fast", "-crf", "20",
                "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
                "-movflags", "+faststart",
                str(segment_out),
            ]
        else:
            cmd = [
                ffmpeg, "-y", "-loglevel", "error",
                "-i", str(entry["video"]),
                "-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
                "-vf", vf,
                "-c:v", "libx264", "-preset", "fast", "-crf", "20",
                "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
                "-map", "0:v:0", "-map", "1:a:0",
                "-shortest",
                "-movflags", "+faststart",
                str(segment_out),
            ]
        _run(cmd, log=False)
        return

    img = str(entry["image"])
    audio = str(entry["audio"]) if entry["audio"] else None
    dur = entry["duration"]

    if audio:
        cmd = [
            ffmpeg, "-y", "-loglevel", "error",
            "-loop", "1", "-i", img,
            "-i", audio,
            "-vf", vf,
            "-c:v", "libx264", "-preset", "fast", "-crf", "20",
            "-c:a", "aac", "-b:a", "192k",
            "-t", f"{dur}",
            "-shortest",
            str(segment_out),
        ]
    else:
        cmd = [
            ffmpeg, "-y", "-loglevel", "error",
            "-loop", "1", "-i", img,
            "-f", "lavfi", "-i", f"anullsrc=channel_layout=stereo:sample_rate=44100",
            "-vf", vf,
            "-c:v", "libx264", "-preset", "fast", "-crf", "20",
            "-c:a", "aac", "-b:a", "192k",
            "-t", f"{dur}",
            "-shortest",
            str(segment_out),
        ]
    _run(cmd, log=False)


def stitch_chapter(
    project_root: Path,
    chapter_id: str,
    output_path: Optional[Path] = None,
    width: int = 1080,
    height: int = 1920,
    prefer_preview_video: bool = False,
    progress_callback=None,
) -> dict:
    ffmpeg = _ffmpeg()
    entries = _collect_shots(project_root, chapter_id, prefer_preview_video)
    if not entries:
        return {"status": "no_shots"}

    print(f"Collected {len(entries)} shots for {chapter_id}")

    with_video = sum(1 for e in entries if e.get("video"))
    with_dialog = sum(1 for e in entries if e.get("audio"))
    silent_still = sum(
        1 for e in entries if not e.get("video") and not e.get("audio")
    )
    print(f"  {with_video} Wan preview videos, {with_dialog} still+dialogue, "
          f"{silent_still} silent stills")

    # Render per-shot segments into a tmpdir
    with tempfile.TemporaryDirectory(prefix="stitch_") as td:
        tdp = Path(td)
        concat_file = tdp / "concat.txt"
        lines = []
        total_duration = 0.0

        for i, e in enumerate(entries):
            seg = tdp / f"seg_{i:04d}.mp4"
            if progress_callback:
                progress_callback(
                    int(5 + 85 * (i / max(1, len(entries)))),
                    f"[{i+1}/{len(entries)}] {e['shot_id']}",
                )
            _build_segment(e, seg, width, height, ffmpeg)
            lines.append(f"file '{seg.as_posix()}'")
            # For preview videos duration is unknown until after transcode;
            # probe segment mp4 to get its duration.
            if e.get("duration") is None:
                probe = subprocess.run(
                    ["ffprobe", "-v", "error", "-show_entries",
                     "format=duration", "-of", "default=nokey=1:noprint_wrappers=1",
                     str(seg)],
                    capture_output=True, text=True,
                )
                try:
                    total_duration += float(probe.stdout.strip())
                except Exception:
                    total_duration += 5.0  # rough fallback
            else:
                total_duration += e["duration"]

        concat_file.write_text("\n".join(lines), encoding="utf-8")

        if output_path is None:
            output_path = project_root / "chapters" / chapter_id / \
                "chapter_preview_vertical.mp4"
        output_path.parent.mkdir(parents=True, exist_ok=True)

        print(f"\nConcatenating into {output_path} (~{total_duration:.1f}s)")
        if progress_callback:
            progress_callback(92, "Concatenating segments...")
        # concat demuxer silently drops audio when it sees any stream
        # parameter variance (AAC init header, timestamp wraparound, etc).
        # concat FILTER is robust — it decodes + re-encodes all inputs
        # into one unified stream.
        segments = [
            line.removeprefix("file '").rstrip("'")
            for line in lines
        ]
        cmd = [ffmpeg, "-y", "-loglevel", "error"]
        for seg in segments:
            cmd.extend(["-i", seg])

        # Build filter: [0:v][0:a][1:v][1:a]...concat=n=N:v=1:a=1[v][a]
        n = len(segments)
        filt = "".join(f"[{i}:v][{i}:a]" for i in range(n))
        filt += f"concat=n={n}:v=1:a=1[v][a]"

        cmd.extend([
            "-filter_complex", filt,
            "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-preset", "fast", "-crf", "20",
            "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
            "-movflags", "+faststart",
            str(output_path),
        ])
        _run(cmd)

    if progress_callback:
        progress_callback(100, f"Stitched {len(entries)} shots")

    return {
        "status": "complete",
        "chapter_id": chapter_id,
        "shot_count": len(entries),
        "duration_sec": round(total_duration, 2),
        "output": str(output_path),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", required=True, help="Project root folder")
    parser.add_argument("--chapter", required=True, help="Chapter id e.g. ch01")
    parser.add_argument("--output", default=None, help="Output mp4 path")
    parser.add_argument("--width", type=int, default=1080)
    parser.add_argument("--height", type=int, default=1920)
    parser.add_argument("--prefer-preview", action="store_true",
                         help="Use preview_vertical.mp4 (Wan-rendered) when available")
    args = parser.parse_args()

    result = stitch_chapter(
        project_root=Path(args.project),
        chapter_id=args.chapter,
        output_path=Path(args.output) if args.output else None,
        width=args.width,
        height=args.height,
        prefer_preview_video=args.prefer_preview,
    )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
