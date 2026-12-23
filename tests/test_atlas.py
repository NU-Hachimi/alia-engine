"""Atlases (docs/textures.md T3b): alia_import.pack_atlas / add_atlas (packing, edge padding, the same bytes for the
same input), the texture entry's region table, materials naming a region (texture="ui/heart": the writer works out
their uv_rect), Texture.regions in the engine, drawing a region on a mesh and in the HUD, and `alia assets`'
atlas = {...}."""

import os
import struct
import sys
import tempfile

import alia_engine as ae
import alia_kit as kit

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
import alia_assets  # noqa: E402
import alia_import  # noqa: E402
import alia_pack  # noqa: E402
from alia_import import AssetError, add_atlas, pack_atlas, read_png, write_png  # noqa: E402
from alia_pack import PackError, PackWriter  # noqa: E402
from png_pixels import near, pixel  # noqa: E402

failures = 0


def check(ok, what):
    global failures
    print(("ok   " if ok else "FAIL ") + what)
    failures += not ok


def raises(fn, kind, needle=""):
    try:
        fn()
    except kind as err:
        return needle in str(err)
    return False


def solid(w, h, rgba):
    return (w, h, bytes(rgba) * (w * h))


RED, GREEN, BLUE, YELLOW = (255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255), (255, 255, 0, 255)

# -- write_png, pack_atlas ----------------------------------------------------------------------------------
img = bytes([1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 22, 23, 24])
check(read_png(write_png(3, 2, img)) == (3, 2, img), "write_png: read_png gives the pixels back")
check(write_png(3, 2, img) == write_png(3, 2, img), "write_png: the same image, the same bytes")

two = {"a": (2, 1, bytes(RED + GREEN)), "b": solid(1, 3, BLUE)}
w, h, rgba, rects = pack_atlas(two, padding=1)
px = lambda x, y: tuple(rgba[(y * w + x) * 4:(y * w + x) * 4 + 4])  # noqa: E731
check(w & (w - 1) == 0 and h % 4 == 0, f"pack_atlas: width a power of two, height a multiple of 4 ({w}x{h})")
ax, ay, aw, ah = rects["a"]
bx, by, bw, bh = rects["b"]
check((aw, ah, bw, bh) == (2, 1, 1, 3), "pack_atlas: each region keeps its size")
inside = lambda r, o: not (r[0] + r[2] + 1 <= o[0] - 1 or o[0] + o[2] + 1 <= r[0] - 1  # noqa: E731
                           or r[1] + r[3] + 1 <= o[1] - 1 or o[1] + o[3] + 1 <= r[1] - 1)
check(not inside(rects["a"], rects["b"]), "pack_atlas: padded regions don't overlap")
check(px(ax, ay) == RED and px(ax + 1, ay) == GREEN and px(bx, by + 2) == BLUE, "pack_atlas: the pixels in place")
check(px(ax - 1, ay) == RED and px(ax + 2, ay) == GREEN and px(ax - 1, ay - 1) == RED and px(ax + 1, ay + 1) == GREEN,
      "pack_atlas: the padding repeats each image's edge (and corners)")
check(pack_atlas(two, padding=1) == (w, h, rgba, rects), "pack_atlas: the same input, the same atlas")
check(raises(lambda: pack_atlas({"big": solid(40, 4, RED)}, max_side=32), AssetError, "don't fit"),
      "pack_atlas: too big for max_side: refused")
check(raises(lambda: pack_atlas({}), AssetError, "no images"), "pack_atlas: nothing to pack: refused")

# -- the pack: regions, materials naming them ---------------------------------------------------------------
QUAD_P = [-1, -1, 0, 1, -1, 0, 1, 1, 0, -1, 1, 0]
QUAD_I = [0, 2, 1, 0, 3, 2]
QUAD_UV = [1, 1, 0, 1, 0, 0, 1, 0]  # seen from the camera at -z: the texture the right way up


def pack(mipmaps=False):
    wr = PackWriter()
    uv = add_atlas(wr, "ui", {"red": solid(4, 4, RED), "green": solid(4, 4, GREEN), "blue": solid(8, 2, BLUE),
                              "yellow": write_png(2, 2, bytes(YELLOW) * 4)}, mipmaps=mipmaps)
    wr.add_material("red", shading="unlit", color="texture", texture="ui/red")
    wr.add_material("blue_half", shading="unlit", color="texture", texture="ui/blue", uv_rect=(0.5, 0, 1, 1))
    for name in ("red", "blue_half"):
        wr.add_mesh(name, QUAD_P, QUAD_I, uv=QUAD_UV, submeshes=[(0, 2, name)])
    return wr, uv


wr, uv = pack()
data = wr.bytes()
entries = alia_pack.read(data)
tex = entries[(alia_pack.TEXTURE, "ui")]
check(alia_pack.texture_regions(tex) == uv and sorted(uv) == ["blue", "green", "red", "yellow"],
      "add_atlas: the texture entry carries the regions (a PNG region too), as add_atlas returned them")
check(data == pack()[0].bytes(), "the same input gives the same pack bytes")


def material_texture(name, entries=entries):
    p = entries[(alia_pack.MATERIAL, name)]
    (n,) = struct.unpack_from("<H", p, alia_pack._MATERIAL.size)
    at = alia_pack._MATERIAL.size + 2
    return p[at:at + n].decode(), struct.unpack_from("<4f", p, at + n)


t, rect = material_texture("red")
check(t == "ui" and all(abs(a - b) < 1e-6 for a, b in zip(rect, uv["red"])),
      "a material naming ui/red: stored as the atlas, uv_rect the region")
t, rect = material_texture("blue_half")
u0, v0, u1, v1 = uv["blue"]
check(t == "ui" and all(abs(a - b) < 1e-6 for a, b in zip(rect, ((u0 + u1) / 2, v0, u1, v1))),
      "its own uv_rect is taken inside the region (the right half)")
bad = PackWriter()
add_atlas(bad, "ui", {"red": solid(2, 2, RED)})
bad.add_material("x", color="texture", texture="ui/nope")
check(raises(bad.bytes, PackError, "ui/nope"), "a region the atlas doesn't have: refused")
# a texture whose own name has a '/' (import_glb's "crate/wood") is that texture, not a region
glb_like = PackWriter()
glb_like.add_texture("crate/wood", write_png(1, 1, bytes(RED)))
glb_like.add_material("wood", color="texture", texture="crate/wood")
check(material_texture("wood", alia_pack.read(glb_like.bytes()))[0] == "crate/wood",
      "a texture named 'crate/wood' (import_glb's names) is that texture, not a region")
check(raises(lambda: PackWriter().add_texture("t", write_png(2, 2, bytes(RED) * 4), regions={"x": (1, 1, 2, 2)}),
             PackError, "inside"), "add_texture: a region outside the image: refused")
plain = PackWriter()
plain.add_texture("t", write_png(1, 1, bytes(RED)))
check(alia_pack.texture_regions(alia_pack.read(plain.bytes())[(alia_pack.TEXTURE, "t")]) == {},
      "a texture without regions: no flag, no table (packs from before atlases are byte-for-byte the same)")

# -- the engine -------------------------------------------------------------------------------------------------
tmp = tempfile.mkdtemp()
try:
    e = ae.Engine(headless=True, size=(640, 360))
except RuntimeError as error:
    print(f"skip the engine part: {error}")
    sys.exit(77 if failures == 0 else 1)
e.frame.sky_top = e.frame.sky_horizon = 0x000000
e.frame.fog_steps = 0
e.frame.eye, e.frame.yaw, e.frame.pitch = (0.0, 0.0, 0.0), 0.0, 0.0
at = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 2]


def shot(mesh=None, hud=None):
    for _ in range(2):
        e.poll()
        if mesh:
            e.draw(mesh, at)
        if hud:
            hud()
        e.end_frame()
    path = os.path.join(tmp, "t.png")
    e.screenshot(path, scene_only=True)
    return path


a = e.load_assets(data)
ui = a.textures["ui"]
check(sorted(ui.regions) == sorted(uv) and all(abs(x - y) < 1e-6 for k in uv for x, y in zip(ui.regions[k], uv[k])),
      "Texture.regions: the atlas's regions, from the pack")
check(all(abs(x - y) < 1e-6 for x, y in zip(e.material(a.materials["red"]).uv_rect, uv["red"])),
      "the region's material: the region's uv_rect")
c = pixel(shot(a.meshes["red"]), 320, 180)
check(near(c, RED[:3]), f"a mesh with the region's material shows that region only ({c})")
c = pixel(shot(a.meshes["blue_half"]), 320, 180)
check(near(c, BLUE[:3]), f"uv_rect inside a region ({c})")
c = pixel(shot(hud=lambda: e.hud_image(ui, 100, 100, 200, 100, src=ui.regions["green"])), 200, 150)
check(near(c, GREEN[:3]), f"hud_image(src=tex.regions[...]) draws that region ({c})")
check(e.load_assets(plain.bytes()).textures["t"].regions == {}, "a texture without regions: Texture.regions is {}")
# with mipmaps (padding 4) the region's colour holds even far away (small mips don't take in a neighbour)
mw, muv = pack(mipmaps=True)
m = e.load_assets(mw.bytes())
far = [0.05, 0, 0, 0, 0, 0.05, 0, 0, 0, 0, 1, 2]
for _ in range(2):
    e.poll()
    e.draw(m.meshes["red"], far)
    e.end_frame()
path = os.path.join(tmp, "far.png")
e.screenshot(path, scene_only=True)
c = pixel(path, 320, 180)
check(near(c, RED[:3], 40), f"mipmaps: a region drawn small keeps its colour ({c})")
e.close()

# -- alia assets: atlas = { ... } ---------------------------------------------------------------------------
root = tempfile.mkdtemp()
os.makedirs(os.path.join(root, "pipeline", "ui"))
for name, colour in (("heart", RED), ("coin", YELLOW)):
    with open(os.path.join(root, "pipeline", "ui", f"{name}.png"), "wb") as f:
        f.write(write_png(4, 4, bytes(colour) * 16))
with open(os.path.join(root, "alia.toml"), "w") as f:
    f.write('''[game]
name = "t"
[[assets.pack]]
out = "assets/ui.apak"
atlas = { ui = ["pipeline/ui/*.png"] }
options = { padding = 2 }
''')
run = lambda *args: alia_assets.main(["--root", root, *args])  # noqa: E731
check(run() == 0, "alia assets: a pack with an atlas")
got = alia_pack.read(open(os.path.join(root, "assets", "ui.apak"), "rb").read())
check(sorted(alia_pack.texture_regions(got[(alia_pack.TEXTURE, "ui")])) == ["coin", "heart"],
      "atlas = {ui = [...]}: one texture, the files' names are its regions")
check(run("--check") == 0, "--check: up to date")
with open(os.path.join(root, "pipeline", "ui", "coin.png"), "wb") as f:
    f.write(write_png(6, 6, bytes(GREEN) * 36))
check(run("--check") == 1, "a region's file changed: stale")

sys.exit(1 if failures else 0)
