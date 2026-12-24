"""Optional Blender rendering of an exported GLB (runs only if `blender` is installed).

Blender is never required: when it is missing the caller gets a clear "unavailable"
answer and the GLB/glTF exports still work.
"""

import shutil
import subprocess
import tempfile
from pathlib import Path

SCRIPT = r'''
import bpy, sys
argv = sys.argv[sys.argv.index("--") + 1:]
src, out = argv[0], argv[1]
bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=src)
scene = bpy.context.scene
bpy.ops.object.camera_add(location=(0, -1, 1))
cam = bpy.context.object
scene.camera = cam
bpy.ops.object.select_all(action="SELECT")
bpy.ops.view3d.camera_to_view_selected() if bpy.context.area else None
for o in scene.objects:
    if o.type == "MESH":
        o.select_set(True)
bpy.ops.object.light_add(type="SUN", location=(0, 0, 100))
scene.render.engine = "BLENDER_WORKBENCH"
scene.render.resolution_x, scene.render.resolution_y = 1280, 800
scene.render.filepath = out
bpy.ops.render.render(write_still=True)
'''


def available() -> bool:
    return shutil.which("blender") is not None


def render_png(glb: bytes, timeout_s: int = 120) -> bytes | None:
    if not available():
        return None
    with tempfile.TemporaryDirectory() as d:
        src, out, py = Path(d) / "m.glb", Path(d) / "m.png", Path(d) / "r.py"
        src.write_bytes(glb)
        py.write_text(SCRIPT)
        subprocess.run(["blender", "-b", "-P", str(py), "--", str(src), str(out)],
                       check=True, timeout=timeout_s, capture_output=True)
        return out.read_bytes() if out.exists() else None
