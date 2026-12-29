"""
apis/mesh_renderer.py
Offscreen multi-angle rendering of character meshes for LoRA training.

Uses trimesh + pyrender (OpenGL offscreen) to render a .glb from N camera
positions orbiting the character at multiple framings (full body, medium,
closeup). Writes paired .png + .txt caption files in the kohya_ss format
so the output folder can be fed directly to LoRATrainingStage.

No GPU required beyond standard OpenGL — this runs on the desktop OpenGL
context, not the ComfyUI GPU queue, so it doesn't contend for VRAM.
"""

import math
import random
from pathlib import Path
from typing import Optional, Callable

import numpy as np
import trimesh
import pyrender


# Framing configurations: (label, vertical extent of visible character)
# - full_body: fit head-to-toe with small margin
# - medium:    mid-thigh to head
# - closeup:   shoulders to head
FRAMINGS = {
    "full_body": 1.10,   # show 110% of total height (small margin)
    "medium":    0.55,   # show ~55% of total height (upper body)
    "closeup":   0.30,   # show ~30% of total height (head + shoulders)
}

# Elevation offsets per framing (relative to vertical center of visible portion)
FRAMING_VERTICAL_OFFSET = {
    "full_body": 0.0,    # center on bbox center
    "medium":    0.25,   # bias up toward torso
    "closeup":   0.38,   # bias up toward head
}


def _look_at(eye: np.ndarray, target: np.ndarray, up: np.ndarray) -> np.ndarray:
    """Build a 4x4 camera pose (OpenGL convention: -Z forward, +Y up)."""
    f = target - eye
    f = f / np.linalg.norm(f)
    s = np.cross(f, up)
    s_norm = np.linalg.norm(s)
    if s_norm < 1e-6:
        # Degenerate — camera looking straight up/down; pick an arbitrary right
        s = np.cross(f, np.array([0.0, 0.0, 1.0]))
        s_norm = np.linalg.norm(s)
    s = s / s_norm
    u = np.cross(s, f)
    M = np.eye(4)
    # OpenGL camera: columns are (right, up, back). Back = -forward.
    M[0:3, 0] = s
    M[0:3, 1] = u
    M[0:3, 2] = -f
    M[0:3, 3] = eye
    return M


class MeshRenderer:
    """
    Renders a GLB mesh from multiple orbiting camera angles at multiple
    framings, writing PNGs and matched captions to an output directory.
    """

    def __init__(
        self,
        image_size: int = 1024,
        background_rgb: tuple = (255, 255, 255),
    ):
        self.image_size = image_size
        self.background_rgb = background_rgb

    def _load_scene(self, glb_path: str) -> tuple:
        """Load a .glb and return (pyrender.Scene, bbox_center, bbox_extent)."""
        tm = trimesh.load(glb_path, force="scene")
        if isinstance(tm, trimesh.Trimesh):
            tm = trimesh.Scene(tm)

        # Compute combined bounding box
        bounds = tm.bounds  # shape (2, 3): [[min], [max]]
        center = (bounds[0] + bounds[1]) / 2.0
        extent = bounds[1] - bounds[0]  # [dx, dy, dz]

        # High ambient + soft multi-light hemisphere approximates a softbox
        # studio. Lower ambient → harder shadows → LoRA bakes in the rig.
        scene = pyrender.Scene(
            ambient_light=np.array([0.75, 0.75, 0.75]),
            bg_color=np.array([
                self.background_rgb[0] / 255.0,
                self.background_rgb[1] / 255.0,
                self.background_rgb[2] / 255.0,
                1.0,
            ]),
        )

        # Add every mesh from the loaded scene, preserving world transforms.
        # smooth=True interpolates normals across triangles — critical for
        # curved surfaces (faces, arms) to avoid visible polygon facets.
        for name, geom in tm.geometry.items():
            if not isinstance(geom, trimesh.Trimesh):
                continue
            try:
                transform, _ = tm.graph.get(name)
            except Exception:
                transform = np.eye(4)
            pr_mesh = pyrender.Mesh.from_trimesh(geom, smooth=True)
            # Force fully-matte PBR so fabric/hair/skin don't blow out to
            # white specular streaks under directional lighting. Preserves
            # base color + normal maps (detail intact), kills metallic/gloss.
            for prim in pr_mesh.primitives:
                mat = prim.material
                if mat is None:
                    continue
                if hasattr(mat, "metallicFactor"):
                    mat.metallicFactor = 0.0
                if hasattr(mat, "roughnessFactor"):
                    mat.roughnessFactor = 1.0
                if hasattr(mat, "metallicRoughnessTexture"):
                    mat.metallicRoughnessTexture = None
            scene.add(pr_mesh, pose=transform)

        return scene, center, extent

    def _compute_camera_pose(
        self,
        bbox_center: np.ndarray,
        bbox_extent: np.ndarray,
        framing: str,
        azimuth_deg: float,
        elevation_deg: float = 0.0,
        yfov_deg: float = 30.0,
    ) -> tuple:
        """
        Compute (camera_pose, target_point) so the framing ratio fills the
        vertical extent of the image.

        framing ratio = (visible character vertical extent) / (image height in
        world units at target distance)
        """
        height = max(bbox_extent[1], 1e-3)  # Y is up for most character GLBs
        ratio = FRAMINGS.get(framing, 1.10)

        # Wanted visible vertical world extent = ratio * full character height
        visible_extent = ratio * height

        # Distance for given vFOV: visible_extent = 2 * dist * tan(vfov/2)
        yfov_rad = math.radians(yfov_deg)
        distance = visible_extent / (2.0 * math.tan(yfov_rad / 2.0))

        # Target point: bias vertically toward the framing center
        vertical_bias = FRAMING_VERTICAL_OFFSET.get(framing, 0.0) * height
        target = bbox_center.copy()
        target[1] += vertical_bias

        # Camera position: rotate around Y axis by azimuth, then tilt by elevation
        az = math.radians(azimuth_deg)
        el = math.radians(elevation_deg)
        cam_dir = np.array([
            math.sin(az) * math.cos(el),
            math.sin(el),
            math.cos(az) * math.cos(el),
        ])
        eye = target + cam_dir * distance

        pose = _look_at(
            eye=eye,
            target=target,
            up=np.array([0.0, 1.0, 0.0]),
        )
        return pose, target

    def _add_soft_studio_lighting(
        self,
        scene: pyrender.Scene,
        target: np.ndarray,
        jitter_deg: float = 0.0,
        rng: Optional[random.Random] = None,
    ):
        """
        Five-light hemisphere rig at low per-light intensity. The sum
        approximates a diffuse softbox setup. High scene ambient does most
        of the shading — these lights just add directional specular bias
        without blowing highlights.

        jitter_deg: random yaw offset applied to the rig so each image sees
        slightly different light angles. Prevents the LoRA from memorizing
        a fixed lighting direction.
        """
        rng = rng or random
        yaw_offset = rng.uniform(-jitter_deg, jitter_deg) if jitter_deg else 0.0

        # (azimuth_world_deg, elevation_deg, intensity)
        # All relative to +Z forward; subject at origin.
        lights = [
            (   0 + yaw_offset, 25, 1.6),   # front mid
            ( -55 + yaw_offset, 15, 1.1),   # front-left
            (  55 + yaw_offset, 15, 1.1),   # front-right
            (   0 + yaw_offset, 65, 1.3),   # top (soft downlight)
            ( 180 + yaw_offset, 20, 0.5),   # back rim (edge)
        ]

        for az_deg, el_deg, intensity in lights:
            az = math.radians(az_deg)
            el = math.radians(el_deg)
            # Put the light 4 units from the subject in the specified direction
            direction = np.array([
                math.sin(az) * math.cos(el),
                math.sin(el),
                math.cos(az) * math.cos(el),
            ])
            eye = target + direction * 4.0
            pose = _look_at(
                eye=eye,
                target=target,
                up=np.array([0.0, 1.0, 0.0]),
            )
            scene.add(
                pyrender.DirectionalLight(color=np.ones(3), intensity=intensity),
                pose=pose,
            )

    def render_multi_angle(
        self,
        glb_path: str,
        output_dir: str,
        trigger_word: str,
        visual_tag: str = "",
        costume: str = "",
        azimuths: Optional[list] = None,
        framings: Optional[list] = None,
        elevation_deg: float = 0.0,
        progress_callback: Optional[Callable] = None,
    ) -> dict:
        """
        Render the mesh at each (framing, azimuth) combination. Writes
        paired .png + .txt (kohya caption) files named:
            {trigger_word}_{framing}_{angle_label}.png

        Returns dict with `images`, `output_dir`, `count`.
        """
        azimuths = azimuths if azimuths is not None else list(range(0, 360, 45))
        framings = framings or ["full_body", "medium", "closeup"]

        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)

        scene, bbox_center, bbox_extent = self._load_scene(glb_path)

        total = len(framings) * len(azimuths)
        written = []
        from PIL import Image

        # Deterministic-per-render seed based on trigger_word so re-renders
        # reproduce the same jitter sequence, but different characters differ.
        rng = random.Random(hash(trigger_word) & 0xFFFFFFFF)

        renderer = pyrender.OffscreenRenderer(self.image_size, self.image_size)
        try:
            camera = pyrender.PerspectiveCamera(yfov=math.radians(30.0), znear=0.05)
            cam_node = scene.add(camera, pose=np.eye(4))

            i = 0
            for framing in framings:
                for az in azimuths:
                    i += 1
                    angle_label = _azimuth_to_label(az)
                    filename = (
                        f"{trigger_word}_{framing}_{angle_label}.png"
                    )
                    pose, target = self._compute_camera_pose(
                        bbox_center=bbox_center,
                        bbox_extent=bbox_extent,
                        framing=framing,
                        azimuth_deg=az,
                        elevation_deg=elevation_deg,
                        yfov_deg=30.0,
                    )
                    scene.set_pose(cam_node, pose=pose)

                    # Fresh lighting per image with ±20° yaw jitter so the
                    # LoRA sees varied light angles and doesn't memorize one rig
                    lights_to_remove = [n for n in list(scene.light_nodes)]
                    for n in lights_to_remove:
                        scene.remove_node(n)
                    self._add_soft_studio_lighting(
                        scene, target=target, jitter_deg=20.0, rng=rng
                    )

                    color, _depth = renderer.render(scene)

                    img_path = out / filename
                    Image.fromarray(color).save(str(img_path), "PNG")

                    caption = _build_caption(
                        trigger_word=trigger_word,
                        framing=framing,
                        angle_label=angle_label,
                        visual_tag=visual_tag,
                        costume=costume,
                    )
                    cap_path = out / f"{trigger_word}_{framing}_{angle_label}.txt"
                    cap_path.write_text(caption, encoding="utf-8")

                    written.append({
                        "filename": filename,
                        "caption": caption,
                        "framing": framing,
                        "azimuth_deg": az,
                    })

                    if progress_callback:
                        pct = int(100 * i / total)
                        progress_callback(pct, f"Rendered {i}/{total}: {filename}")
        finally:
            renderer.delete()

        return {
            "output_dir": str(out),
            "count": len(written),
            "images": written,
        }


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------

_AZIMUTH_LABELS = [
    (0,   "front"),
    (45,  "front_right"),
    (90,  "right"),
    (135, "back_right"),
    (180, "back"),
    (225, "back_left"),
    (270, "left"),
    (315, "front_left"),
]


def _azimuth_to_label(az: int) -> str:
    """Map azimuth degrees to a human-readable label."""
    az = az % 360
    for deg, label in _AZIMUTH_LABELS:
        if az == deg:
            return label
    # For non-standard angles, use degree form
    return f"az{az:03d}"


def _build_caption(
    trigger_word: str,
    framing: str,
    angle_label: str,
    visual_tag: str = "",
    costume: str = "",
) -> str:
    """Build a kohya-style caption. trigger_word is always first (keep_tokens=1)."""
    parts = [trigger_word]
    framing_desc = {
        "full_body": "full body shot, standing, head to toe visible",
        "medium":    "medium shot, waist up",
        "closeup":   "close-up portrait, head and shoulders",
    }.get(framing, framing)
    parts.append(framing_desc)
    parts.append(f"{angle_label.replace('_', ' ')} view")
    if visual_tag:
        parts.append(visual_tag)
    if costume:
        parts.append(f"wearing {costume}")
    parts.append("photorealistic, plain white studio background, even lighting")
    return ", ".join(parts)
