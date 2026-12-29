"""
apis/webgl_mesh_renderer.py
WebGL-backed mesh renderer using Playwright + <model-viewer>.

Replaces the pyrender implementation to get proper PBR with image-based
lighting — matches exactly what the UI's 3D mesh viewer shows. No baked
highlights, no plastic specular artifacts, no polygon facets.

Flow per frame:
  1. Serve a minimal HTML page that loads the character's .glb via model-viewer
  2. Set `cameraOrbit` for the desired angle/framing
  3. Wait for model-viewer to finish its next render cycle
  4. Call model-viewer's toBlob() and save as PNG

Same public API as the pyrender version — MeshRenderer.render_multi_angle —
so the stage code doesn't change.
"""

import base64
import math
import random
import re
import time
import urllib.parse
from pathlib import Path
from typing import Callable, Optional

from playwright.sync_api import sync_playwright


# Vertical field-of-view per framing (narrower = more zoomed in).
# Camera distance is held constant (auto-fit by model-viewer); we vary
# FOV to change framing. Much more predictable than distance math with
# model-viewer's auto-fit behavior.
FRAMING_FOV_DEG = {
    "full_body": 30.0,   # baseline — whole character visible
    "medium":    14.0,   # ~2x zoom — waist up
    "closeup":    7.0,   # ~4x zoom — head and shoulders
}

# Vertical offset for the camera target relative to mesh center, as a
# fraction of total mesh height. Shifts the zoom "focal point" up.
FRAMING_VERTICAL_OFFSET = {
    "full_body": 0.0,
    "medium":    0.25,
    "closeup":   0.38,
}


_HTML_TEMPLATE = """<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <script type="module"
    src="https://cdn.jsdelivr.net/npm/@google/model-viewer@3.5.0/dist/model-viewer.min.js">
  </script>
  <style>
    html, body { margin: 0; padding: 0; background: __BG__; overflow: hidden; }
    model-viewer {
      width: __W__px; height: __H__px;
      --poster-color: transparent;
      background: __BG__;
    }
  </style>
</head>
<body>
  <model-viewer
    id="mv"
    src="__GLB_URL__"
    environment-image="neutral"
    exposure="1.0"
    shadow-intensity="0"
    min-camera-orbit="auto auto 1%"
    max-camera-orbit="auto auto auto"
    disable-tap
    disable-zoom
    interaction-prompt="none"
    tone-mapping="neutral"
    style="background: __BG__; image-rendering: high-quality;"
  ></model-viewer>
  <script>
    window.__ready = false;
    const mv = document.getElementById('mv');
    mv.addEventListener('load', () => { window.__ready = true; });
    mv.addEventListener('error', (e) => { window.__error = String(e.detail || e); });

    // Programmatic render: set camera, wait one frame, grab PNG blob.
    window.renderFrame = async (theta, phi, radius, fov) => {
      mv.fieldOfView = fov + 'deg';
      const rr = (radius === 'auto') ? 'auto' : (radius + 'm');
      mv.cameraOrbit = theta + 'deg ' + phi + 'deg ' + rr;
      // Ensure model-viewer processes the attribute change
      await new Promise(r => requestAnimationFrame(r));
      await new Promise(r => requestAnimationFrame(r));
      // Let rendering settle for IBL/shadow passes
      await new Promise(r => setTimeout(r, 50));
      const blob = await mv.toBlob({ mimeType: 'image/png', idealAspect: false });
      return new Promise((resolve) => {
        const reader = new FileReader();
        reader.onload = () => resolve(reader.result);
        reader.readAsDataURL(blob);
      });
    };

    // Expose mesh bounds so Python can compute framing distances.
    window.getBounds = () => {
      const sz = mv.getDimensions();  // returns {x, y, z} in meters
      const c  = mv.getCameraTarget(); // current target point
      return { size: sz, target: c };
    };
  </script>
</body>
</html>
"""


class WebGLMeshRenderer:
    """
    Public API matches apis.mesh_renderer.MeshRenderer so callers stay the same.
    """

    def __init__(
        self,
        image_size: int = 1024,
        background_rgb: tuple = (255, 255, 255),
    ):
        self.image_size = image_size
        self.background_rgb = background_rgb

    # ------------------------------------------------------------------
    # Public: render N angles × framings
    # ------------------------------------------------------------------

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
        azimuths = azimuths if azimuths is not None else list(range(0, 360, 45))
        framings = framings or ["full_body", "medium", "closeup"]

        out = Path(output_dir)
        out.mkdir(parents=True, exist_ok=True)

        glb_file = Path(glb_path).resolve()
        if not glb_file.exists():
            raise FileNotFoundError(f"Mesh not found: {glb_path}")

        bg_hex = "#{:02x}{:02x}{:02x}".format(*self.background_rgb)
        html = (
            _HTML_TEMPLATE
            .replace("__GLB_URL__", f"/mesh.glb")  # served via route interception
            .replace("__W__", str(self.image_size))
            .replace("__H__", str(self.image_size))
            .replace("__BG__", bg_hex)
        )

        # Deterministic-per-render seed (reproducible across re-renders)
        rng = random.Random(hash(trigger_word) & 0xFFFFFFFF)
        total = len(framings) * len(azimuths)
        written = []

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            # device_scale_factor=2 gives model-viewer a higher-DPR canvas
            # so the rendered buffer is ~2x the CSS size. We downsample
            # back to self.image_size in PIL to land on an exact square
            # at the requested resolution (model-viewer was clamping to
            # ~808 at DPR=1).
            context = browser.new_context(
                viewport={"width": self.image_size, "height": self.image_size},
                device_scale_factor=2,
            )
            page = context.new_page()

            # Intercept the two requests we actually need. Everything else is
            # either model-viewer's own CDN load (let it through) or irrelevant.
            def _route(route):
                url = route.request.url
                if url.endswith("/mesh.glb") or url.endswith("%2Fmesh.glb"):
                    route.fulfill(
                        status=200,
                        content_type="model/gltf-binary",
                        body=glb_file.read_bytes(),
                    )
                elif url.endswith("/index.html") or url.endswith("/"):
                    route.fulfill(
                        status=200,
                        content_type="text/html",
                        body=html,
                    )
                else:
                    route.continue_()

            page.route("**/mesh.glb", _route)
            page.route("http://mesh.local/", _route)
            page.route("http://mesh.local/index.html", _route)

            # Navigate to a stable dummy origin so relative URLs resolve.
            page.goto("http://mesh.local/", wait_until="domcontentloaded")

            # Wait for model-viewer to load the mesh
            page.wait_for_function("window.__ready === true", timeout=60000)

            bounds = page.evaluate("window.getBounds()")
            height_m = max(float(bounds["size"]["y"]), 1e-3)
            target_y = float(bounds["target"]["y"])

            # Use model-viewer's auto-fit distance once (via 'auto' in
            # cameraOrbit) — its internal logic picks a radius that frames
            # the whole mesh. We then vary fieldOfView to zoom in/out.
            i = 0
            for framing in framings:
                fov = FRAMING_FOV_DEG.get(framing, 30.0)
                vertical_bias = FRAMING_VERTICAL_OFFSET.get(framing, 0.0) * height_m

                # Shift the camera target upward so closeups center on the head
                # rather than the bbox center (which sits around mid-torso).
                page.evaluate(
                    f"document.getElementById('mv').cameraTarget = "
                    f"'{bounds['target']['x']}m "
                    f"{target_y + vertical_bias}m "
                    f"{bounds['target']['z']}m';"
                )

                # Per-image light jitter is not meaningful with IBL.
                _ = rng.random()

                for az in azimuths:
                    i += 1
                    theta = az
                    phi = 90.0 - elevation_deg

                    # radius='auto' lets model-viewer pick; fov controls zoom.
                    data_url = page.evaluate(
                        "({t, p, fov}) => window.renderFrame(t, p, 'auto', fov)",
                        {"t": theta, "p": phi, "fov": fov},
                    )
                    png_bytes = _decode_data_url(data_url)

                    angle_label = _azimuth_to_label(az)
                    filename = f"{trigger_word}_{framing}_{angle_label}.png"
                    img_path = out / filename

                    # Downsample from the 2x-DPR render to the requested
                    # image_size using Lanczos so the polygon facets get
                    # smoothed via resample anti-aliasing.
                    from PIL import Image as _PILImage
                    import io as _io
                    im = _PILImage.open(_io.BytesIO(png_bytes))
                    target = (self.image_size, self.image_size)
                    if im.size != target:
                        im = im.resize(target, _PILImage.LANCZOS)
                    im.save(str(img_path), "PNG")

                    caption = _build_caption(
                        trigger_word=trigger_word,
                        framing=framing,
                        angle_label=angle_label,
                        visual_tag=visual_tag,
                        costume=costume,
                    )
                    (out / f"{trigger_word}_{framing}_{angle_label}.txt").write_text(
                        caption, encoding="utf-8"
                    )

                    written.append({
                        "filename": filename,
                        "caption": caption,
                        "framing": framing,
                        "azimuth_deg": az,
                    })

                    if progress_callback:
                        pct = int(100 * i / total)
                        progress_callback(pct, f"Rendered {i}/{total}: {filename}")

            context.close()
            browser.close()

        return {
            "output_dir": str(out),
            "count": len(written),
            "images": written,
            "backend": "webgl",
        }


# ------------------------------------------------------------------
# Helpers (shared shape with pyrender variant)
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
    az = az % 360
    for deg, label in _AZIMUTH_LABELS:
        if az == deg:
            return label
    return f"az{az:03d}"


def _build_caption(
    trigger_word: str,
    framing: str,
    angle_label: str,
    visual_tag: str = "",
    costume: str = "",
) -> str:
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


def _decode_data_url(data_url: str) -> bytes:
    m = re.match(r"data:[^;]+;base64,(.*)", data_url, re.DOTALL)
    if not m:
        raise ValueError("toBlob did not return a base64 data URL")
    return base64.b64decode(m.group(1))
