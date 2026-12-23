"""Importing art (docs/import.md, I1): read_png for every PNG kind, read_glb (node transforms, mirrored nodes,
normalized colours, .gltf with files next to it, what's refused), import_glb into packs that the engine draws right,
and `alia assets` (incremental, --check, --force, the game's builder). I2: the node hierarchy as a rig (drawn the same
as the merged mesh), a plugin's builder ([assets] plugins, plugin.toml [pipeline] build) and the budgets."""

import json
import math
import os
import shutil
import struct
import sys
import tempfile
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
import alia_assets  # noqa: E402
import alia_import  # noqa: E402
from alia_import import AssetError, import_glb, read_glb, read_png  # noqa: E402
from alia_pack import PackWriter  # noqa: E402

failures = 0


def check(ok, what):
    global failures
    print(("ok   " if ok else "FAIL ") + what)
    failures += not ok


def raises(fn, needle=""):
    try:
        fn()
    except (AssetError, ValueError) as err:
        return needle in str(err)
    return False


# ---- PNG writer (every colour type / depth / filter) -----------------------------------------------------------

def png_bytes(w, h, ctype, depth, rows, plte=None, trns=None, filters=(0,)):
    """rows: per row, the raw (unfiltered) bytes; each row filtered with filters[y % len]."""
    bpp = max(1, ({0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype] * depth) // 8)
    out, prev = b"", bytes(len(rows[0]))
    for y, row in enumerate(rows):
        f = filters[y % len(filters)]
        enc = bytearray()
        for k, v in enumerate(row):
            a = row[k - bpp] if k >= bpp else 0
            b, c = prev[k], prev[k - bpp] if k >= bpp else 0
            p = a + b - c
            pr = a if abs(p - a) <= abs(p - b) and abs(p - a) <= abs(p - c) else b if abs(p - b) <= abs(p - c) else c
            enc.append((v - (0, a, b, (a + b) // 2, pr)[f]) & 0xFF)
        out += bytes([f]) + bytes(enc)
        prev = row
    chunk = lambda kind, data: (struct.pack(">I", len(data)) + kind + data
                                + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF))
    body = chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, depth, ctype, 0, 0, 0))
    if plte:
        body += chunk(b"PLTE", plte)
    if trns:
        body += chunk(b"tRNS", trns)
    return b"\x89PNG\r\n\x1a\n" + body + chunk(b"IDAT", zlib.compress(out)) + chunk(b"IEND", b"")


def rgba_png(w, h, fn):
    return png_bytes(w, h, 6, 8, [bytes(c for x in range(w) for c in fn(x, y)) for y in range(h)])


px = lambda rgba, w, x, y: tuple(rgba[(y * w + x) * 4:(y * w + x) * 4 + 4])
RGBA = [(255, 0, 0, 255), (0, 255, 0, 128), (0, 0, 255, 0), (10, 20, 30, 255)]
img = rgba_png(2, 2, lambda x, y: RGBA[y * 2 + x])
check(read_png(img) == (2, 2, bytes(c for p in RGBA for c in p)), "read_png: RGBA 8-bit")
rows = [bytes(c for x in range(3) for c in (x * 40, y * 50, 7, 200)) for y in range(4)]
w, h, d = read_png(png_bytes(3, 4, 6, 8, rows, filters=(0, 1, 2, 3, 4)))
check(all(px(d, 3, x, y) == (x * 40, y * 50, 7, 200) for x in range(3) for y in range(4)), "read_png: all five filters")
w, h, d = read_png(png_bytes(2, 1, 2, 8, [bytes([1, 2, 3, 9, 9, 9])], trns=struct.pack(">3H", 9, 9, 9)))
check(px(d, 2, 0, 0) == (1, 2, 3, 255) and px(d, 2, 1, 0) == (9, 9, 9, 0), "read_png: RGB with a tRNS colour key")
w, h, d = read_png(png_bytes(2, 1, 2, 16, [struct.pack(">6H", 65535, 0, 32768, 256, 512, 1024)]))
check(px(d, 2, 0, 0) == (255, 0, 128, 255) and px(d, 2, 1, 0) == (1, 2, 4, 255), "read_png: 16-bit RGB")
w, h, d = read_png(png_bytes(8, 1, 0, 1, [bytes([0b10100000])]))
check([px(d, 8, x, 0)[0] for x in range(4)] == [255, 0, 255, 0], "read_png: 1-bit grey")
w, h, d = read_png(png_bytes(2, 1, 4, 8, [bytes([100, 50, 200, 255])]))
check(px(d, 2, 0, 0) == (100, 100, 100, 50), "read_png: grey + alpha")
w, h, d = read_png(png_bytes(4, 1, 3, 4, [bytes([0x01, 0x20])], plte=bytes([0, 0, 0, 255, 0, 0, 0, 255, 0]),
                             trns=bytes([255, 128])))
check([px(d, 4, x, 0) for x in range(4)] == [(0, 0, 0, 255), (255, 0, 0, 128), (0, 255, 0, 255), (0, 0, 0, 255)],
      "read_png: 4-bit palette with tRNS alpha")
check(raises(lambda: read_png(b"nope"), "not a PNG"), "read_png refuses what isn't a PNG")


# ---- glTF writer --------------------------------------------------------------------------------------------------

class Gltf:
    def __init__(self):
        self.doc = {"asset": {"version": "2.0"}, "scenes": [{"nodes": []}], "scene": 0, "nodes": [], "meshes": [],
                    "accessors": [], "bufferViews": [], "buffers": [], "materials": []}
        self.bin = bytearray()

    def view(self, data):
        while len(self.bin) % 4:
            self.bin.append(0)
        self.doc["bufferViews"].append({"buffer": 0, "byteOffset": len(self.bin), "byteLength": len(data)})
        self.bin += data
        return len(self.doc["bufferViews"]) - 1

    def accessor(self, values, ctype, kind, normalized=False):
        fmt = {5126: "f", 5121: "B", 5123: "H", 5125: "I"}[ctype]
        n = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}[kind]
        a = {"bufferView": self.view(struct.pack(f"<{len(values)}{fmt}", *values)), "componentType": ctype,
             "count": len(values) // n, "type": kind}
        if normalized:
            a["normalized"] = True
        if kind == "VEC3" and ctype == 5126:
            a["min"] = [min(values[k::3]) for k in range(3)]
            a["max"] = [max(values[k::3]) for k in range(3)]
        self.doc["accessors"].append(a)
        return len(self.doc["accessors"]) - 1

    def mesh(self, prims):
        self.doc["meshes"].append({"primitives": prims})
        return len(self.doc["meshes"]) - 1

    def prim(self, pos, idx, material=None, colors=None, uv=None):
        p = {"attributes": {"POSITION": self.accessor(pos, 5126, "VEC3")}, "indices": self.accessor(idx, 5123, "SCALAR")}
        if colors:
            p["attributes"]["COLOR_0"] = self.accessor(colors, 5121, "VEC4", normalized=True)
        if uv:
            p["attributes"]["TEXCOORD_0"] = self.accessor(uv, 5126, "VEC2")
        if material is not None:
            p["material"] = material
        return p

    def node(self, root=True, **kw):
        self.doc["nodes"].append(kw)
        k = len(self.doc["nodes"]) - 1
        if root:
            self.doc["scenes"][0]["nodes"].append(k)
        return k

    def material(self, **kw):
        self.doc["materials"].append(kw)
        return len(self.doc["materials"]) - 1

    def image(self, data, name):
        self.doc.setdefault("images", []).append({"bufferView": self.view(data), "mimeType": "image/png", "name": name})
        self.doc.setdefault("samplers", []).append({"magFilter": 9728, "wrapS": 33071, "wrapT": 33071})
        self.doc.setdefault("textures", []).append({"source": len(self.doc["images"]) - 1,
                                                    "sampler": len(self.doc["samplers"]) - 1})
        return len(self.doc["textures"]) - 1

    def glb(self):
        if not self.doc["materials"]:
            del self.doc["materials"]
        self.doc["buffers"] = [{"byteLength": len(self.bin)}]
        js = json.dumps(self.doc).encode()
        js += b" " * (-len(js) % 4)
        binary = bytes(self.bin) + bytes(-len(self.bin) % 4)
        body = struct.pack("<II", len(js), 0x4E4F534A) + js + struct.pack("<II", len(binary), 0x004E4942) + binary
        return struct.pack("<4sII", b"glTF", 2, 12 + len(body)) + body


QUAD_P = [1, -1, 0, -1, -1, 0, -1, 1, 0, 1, 1, 0]  # 2 x 2 m, facing -Z (a camera at yaw 0 sees it), as kit.quad
QUAD_I = [0, 1, 2, 0, 2, 3]
QUAD_UV = [0, 1, 1, 1, 1, 0, 0, 0]
QUAD4 = rgba_png(2, 2, lambda x, y: [(255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255), (255, 255, 255, 255)][y * 2 + x])
LEAF = rgba_png(2, 2, lambda x, y: (40, 200, 40, 255) if x == 0 else (0, 0, 0, 0))

g = Gltf()
tex = g.image(QUAD4, "quad4")
leaf_tex = g.image(LEAF, "leaf")
pic = g.material(name="picture", pbrMetallicRoughness={"baseColorTexture": {"index": tex}})
leaf = g.material(name="leaf", alphaMode="MASK", doubleSided=True, pbrMetallicRoughness={"baseColorTexture": {"index": leaf_tex}})
glass = g.material(name="glass", alphaMode="BLEND", pbrMetallicRoughness={"baseColorFactor": [0.2140, 0.2140, 0.2140, 0.5]})
glow = g.material(name="glow", extensions={"KHR_materials_unlit": {}}, emissiveFactor=[1, 0, 0],
                  pbrMetallicRoughness={"baseColorFactor": [1, 1, 1, 1]})
picture = g.mesh([g.prim(QUAD_P, QUAD_I, pic, uv=QUAD_UV)])
# vertex colours (normalized bytes, linear): 55 ~ linear 0.2157 -> display ~128
painted = g.mesh([g.prim(QUAD_P, QUAD_I, glass, colors=[55, 55, 55, 255] * 4),
                  g.prim([v + (2 if k % 3 == 0 else 0) for k, v in enumerate(QUAD_P)], QUAD_I, glow)])
card = g.mesh([g.prim(QUAD_P, QUAD_I, leaf, uv=QUAD_UV)])
child = g.node(root=False, name="lid", mesh=painted, translation=[0, 0, 1],
               rotation=[0, math.sin(math.pi / 4), 0, math.cos(math.pi / 4)], scale=[2, 1, 1])
g.node(name="crate", mesh=picture, translation=[0, 1, 0], children=[child])
g.node(name="mirror", mesh=card, scale=[-1, 1, 1], translation=[5, 0, 0])
GLB = g.glb()

# ---- read_glb -----------------------------------------------------------------------------------------------------
warn = []
s = read_glb(GLB, merge=False, warnings=warn)
names = [m.name for m in s.meshes]
check(names == ["crate", "lid", "mirror"], f"read_glb merge=False: a mesh per node, named after it ({names})")
crate, lid, mirror = s.meshes
check(crate.positions[:3] == [1, 0, 0], f"the node's translation is applied ({crate.positions[:3]})")
# lid: scale x2 on X, then 90 deg about Y, then +1 Z, then the parent's +1 Y. Its vertex (1, -1, 0) -> scaled (2, -1, 0)
# -> rotated about Y by 90 deg: (0, -1, -2) -> + (0, 0, 1) + (0, 1, 0) = (0, 0, -1)
got = [round(v, 5) for v in lid.positions[:3]]
check(got == [0, 0, -1], f"a child's TRS under its parent's, in order (scale, rotate, translate) ({got})")
check(lid.parts == [(0, 2, glass), (2, 2, glow)] and lid.vertices == 8, f"one part per primitive ({lid.parts})")
check(abs(lid.colors[0] - 55 / 255) < 1e-6 and lid.colors[4 * 4:4 * 4 + 4] == [1.0] * 4,
      "COLOR_0 normalized bytes -> 0..1; a primitive without colours is white")
check(mirror.indices[:3] == [0, 2, 1], f"a mirroring node turns the winding round ({mirror.indices[:3]})")
merged = read_glb(GLB).meshes
check(len(merged) == 1 and merged[0].vertices == 16 and len(merged[0].parts) == 4,
      "read_glb merge=True: the whole scene in one mesh, every primitive a part")
check([m.name for m in s.materials] == ["picture", "leaf", "glass", "glow"] and s.materials[3].unlit
      and s.materials[0].texture == 0 and s.materials[0].wrap == "clamp" and s.materials[0].filter == "nearest",
      "materials: names, unlit, texture with the sampler's wrap and filter")
check([i.name for i in s.images] == ["quad4", "leaf"] and s.images[0].data == QUAD4, "embedded images as they are")
scaled = read_glb(GLB, scale=0.01).meshes[0]
check(abs(scaled.positions[1] - 0.0) < 1e-9 and abs(scaled.positions[0] - 0.01) < 1e-9, "scale= scales positions")

bad = Gltf()
bad.node(mesh=bad.mesh([bad.prim(QUAD_P, QUAD_I)]))
bad.doc["extensionsRequired"] = ["KHR_draco_mesh_compression"]
check(raises(lambda: read_glb(bad.glb()), "KHR_draco_mesh_compression"), "a file needing Draco is refused, by name")
lines = Gltf()
p = lines.prim(QUAD_P, QUAD_I)
p["mode"] = 1
lines.node(mesh=lines.mesh([p]))
check(raises(lambda: read_glb(lines.glb()), "only triangles"), "lines are refused")
check(raises(lambda: read_glb(b"{}"), "glTF 2.0"), "not glTF 2.0: refused")

with tempfile.TemporaryDirectory() as tmp:
    # .gltf with a .bin and a .png next to it
    t = Gltf()
    t.node(name="sign", mesh=t.mesh([t.prim(QUAD_P, QUAD_I, t.material(name="m", pbrMetallicRoughness={
        "baseColorTexture": {"index": 0}}), uv=QUAD_UV)]))
    t.doc["images"] = [{"uri": "sign face.png"}]
    t.doc["textures"] = [{"source": 0}]
    t.doc["buffers"] = [{"uri": "sign.bin", "byteLength": len(t.bin)}]
    with open(os.path.join(tmp, "sign.bin"), "wb") as f:
        f.write(t.bin)
    with open(os.path.join(tmp, "sign face.png"), "wb") as f:
        f.write(QUAD4)
    with open(os.path.join(tmp, "sign.gltf"), "w") as f:
        json.dump(t.doc, f)
    s = read_glb(os.path.join(tmp, "sign.gltf"))
    check(s.meshes[0].triangles == 2 and s.images[0].data == QUAD4 and s.images[0].name == "sign face",
          ".gltf: its .bin and image read from next to it")

# ---- import_glb into a pack ---------------------------------------------------------------------------------------
w = PackWriter()
warn = []
out = import_glb(w, GLB, prefix="crate", merge=False, warnings=warn)
check(out == {"meshes": ["crate/crate", "crate/lid", "crate/mirror"],
              "materials": ["crate/picture", "crate/glass", "crate/glow", "crate/leaf"],
              "textures": ["crate/quad4", "crate/leaf"], "rigs": []}, f"import_glb: what it added, by prefix ({out})")
check(any("emissive" in x for x in warn), f"what isn't carried over is warned about ({len(warn)} warnings)")
data = w.bytes()
w2 = PackWriter()
import_glb(w2, GLB, prefix="crate", merge=False)
check(w2.bytes() == data, "the same file gives the same pack")
wp = PackWriter()
import_glb(wp, GLB, prefix="p", colors="palette", shading="flat")
check(len(wp.bytes()) > 0, "colors='palette' builds")
big = Gltf()
n = 70000
big.node(mesh=big.mesh([{"attributes": {"POSITION": big.accessor([0.0] * (3 * n), 5126, "VEC3")},
                         "indices": big.accessor(list(range(n - n % 3)), 5125, "SCALAR")}]))
check(raises(lambda: import_glb(PackWriter(), big.glb(), prefix="big"), "65535"), "over 65535 vertices: an error naming it")


# ---- I2: the node hierarchy as a rigid rig ------------------------------------------------------------------------
BOX_P = [0.2, 0.2, 0.2, -0.2, 0.2, 0.2, -0.2, -0.2, 0.2, 0.2, -0.2, 0.2,
         0.2, 0.2, -0.2, -0.2, 0.2, -0.2, -0.2, -0.2, -0.2, 0.2, -0.2, -0.2]
BOX_I = [0, 1, 2, 0, 2, 3, 5, 4, 7, 5, 7, 6, 4, 0, 3, 4, 3, 7, 1, 5, 6, 1, 6, 2, 4, 5, 1, 4, 1, 0, 3, 2, 6, 3, 6, 7]
q90y = [0, math.sin(math.pi / 4), 0, math.cos(math.pi / 4)]   # +X -> -Z
rg = Gltf()
red = rg.material(name="red", pbrMetallicRoughness={"baseColorFactor": [1, 0.05, 0.05, 1]})
blue = rg.material(name="blue", pbrMetallicRoughness={"baseColorFactor": [0.05, 0.1, 1, 1]})
box_red, box_blue = rg.mesh([rg.prim(BOX_P, BOX_I, red)]), rg.mesh([rg.prim(BOX_P, BOX_I, blue)])
hand = rg.node(root=False, name="hand", translation=[0.5, 0, 0])
arm = rg.node(root=False, name="arm", mesh=box_blue, translation=[1, 0, 0], scale=[2, 1, 1], children=[hand])
rg.node(name="body", mesh=box_red, translation=[0, 1, 0], rotation=q90y, children=[arm])
mirror = rg.node(name="body", mesh=box_red, translation=[0, 0, 3], scale=[-1, 1, 1])   # same name: made unique
RIG_GLB = rg.glb()

near3 = lambda a, b: all(abs(x - y) < 1e-5 for x, y in zip(a, b))
rs = read_glb(RIG_GLB, rig=True)
check([n.name for n in rs.nodes] == ["body", "arm", "hand", "body.2"] and [n.parent for n in rs.nodes] == [None, 0, 1, None],
      f"rig=True: every node a bone, parents first, names made unique ({rs.nodes})")
check(near3(rs.nodes[0].offset, (0, 1, 0)) and near3(rs.nodes[1].offset, (0, 0, -1)) and near3(rs.nodes[2].offset, (0, 0, -1)),
      f"offsets: the pivots' differences in rig space, parents' rotation and scale applied "
      f"({[n.offset for n in rs.nodes[:3]]})")
check(rs.nodes[2].mesh is None and [m.name for m in rs.meshes] == ["body", "arm", "body.2"],
      "an empty node is a bone without a mesh")
armm = rs.meshes[1]
xs = [armm.positions[3 * v] for v in range(armm.vertices)]
zs = [armm.positions[3 * v + 2] for v in range(armm.vertices)]
check(abs(min(zs) + 0.4) < 1e-5 and abs(max(zs) - 0.4) < 1e-5 and abs(max(xs) - 0.2) < 1e-5,
      f"a bone's mesh: its rotation and scale (x 2, then turned to -z) baked in, about its pivot "
      f"(x ..{max(xs):.3f}, z {min(zs):.3f}..{max(zs):.3f})")
check(read_glb(RIG_GLB, rig=True, scale=0.5).nodes[1].offset[2] == -0.5, "rig offsets times scale")

w = PackWriter()
out = import_glb(w, RIG_GLB, prefix="r", rig="robot")
check(out["rigs"] == ["robot"] and out["meshes"] == ["r/body", "r/arm", "r/body.2"],
      f"import_glb(rig=...): the rig and one mesh per node with a mesh ({out['rigs']} {out['meshes']})")
check(import_glb(PackWriter(), RIG_GLB, prefix="r", rig=True)["rigs"] == ["r"], "rig=True: named after the prefix")
check(raises(lambda: import_glb(PackWriter(), RIG_GLB, prefix="r", rig=3), "rig"), "rig must be a name")
check(import_glb(PackWriter(), RIG_GLB, prefix="r")["rigs"] == [], "no rig unless asked")
RIG_PACK = w.bytes()
looped = Gltf()
looped.node(name="a", mesh=looped.mesh([looped.prim(QUAD_P, QUAD_I)]), children=[0])
check(raises(lambda: read_glb(looped.glb(), rig=True), "ancestor"), "a node that is its own ancestor: an error")

# ---- in the engine ------------------------------------------------------------------------------------------------
try:
    import alia_engine as ae
except ImportError:
    ae = None
if ae is not None:
    from png_pixels import near, pixels

    e = ae.Engine(headless=True, size=(640, 360))
    e.frame.sky_top = e.frame.sky_horizon = 0x000000
    e.frame.fog_steps = 0
    e.frame.eye, e.frame.yaw, e.frame.pitch = (0.0, 0.0, 0.0), 0.0, 0.0
    at = lambda x, y, z: [1, 0, 0, x, 0, 1, 0, y, 0, 0, 1, z]
    tmp = tempfile.mkdtemp()

    def shot(mesh, model):
        for _ in range(2):
            e.poll()
            e.draw(mesh, model)
            e.end_frame()
        path = os.path.join(tmp, "t.png")
        e.screenshot(path, scene_only=True)
        return pixels(path)

    a = e.load_assets(data)
    check(sorted(a.textures) == ["crate/leaf", "crate/quad4"], "the imported pack loads")
    m = e.material(a.materials["crate/picture"])
    m.shading = ae.Shading.UNLIT
    e.update_material(a.materials["crate/picture"], m)  # unlit: the texture as it is
    p = shot(a.meshes["crate/crate"], at(0, -1, 2))           # the node's +1 Y taken back
    tl, tr, bl, br = p(260, 120), p(380, 120), p(260, 240), p(380, 240)
    check(near(tl, (255, 0, 0)) and near(tr, (0, 255, 0)) and near(bl, (0, 0, 255)) and near(br, (255, 255, 255)),
          f"a glTF textured quad: the right way up and round, facing a camera at yaw 0 ({tl} {tr} {bl} {br})")
    check(e.material(a.materials["crate/leaf"]).alpha_mode == ae.AlphaMode.CUTOUT
          and e.material(a.materials["crate/leaf"]).double_sided, "MASK -> CUTOUT, doubleSided kept")
    g2 = e.material(a.materials["crate/glass"])
    check(g2.alpha_mode == ae.AlphaMode.BLEND and abs(g2.opacity - 0.5) < 1e-6 and g2.color == ae.ColorSource.VERTEX,
          "BLEND -> BLEND with the factor's alpha as opacity, vertex colours")
    check(e.material(a.materials["crate/glow"]).shading == ae.Shading.UNLIT, "KHR_materials_unlit -> UNLIT")
    # the colour: base factor 0.214 x COLOR_0 55/255 (both linear) -> display ~ 0.046 linear ~ 61
    one = Gltf()
    one.node(mesh=one.mesh([one.prim(QUAD_P, QUAD_I, one.material(name="c", extensions={"KHR_materials_unlit": {}},
                                     pbrMetallicRoughness={"baseColorFactor": [0.2140, 0.5, 1.0, 1]}))]))
    wq = PackWriter()
    import_glb(wq, one.glb(), prefix="q")
    c = shot(e.load_assets(wq.bytes()).meshes["q"], at(0, 0, 2))(320, 180)
    check(near(c, (128, 188, 255), 3), f"linear base colour -> display colour, unlit as it is ({c}, want ~128 188 255)")
    wq = PackWriter()
    import_glb(wq, one.glb(), prefix="q", colors="palette")
    c = shot(e.load_assets(wq.bytes()).meshes["q"], at(0, 0, 2))(320, 180)
    check(near(c, (170, 210, 240), 3), f"colors='palette': snapped to the nearest palette colour (sky) ({c})")

    # I2: the rig spawned at rest draws exactly what the merged import draws
    merged_pack = PackWriter()
    import_glb(merged_pack, RIG_GLB, prefix="m")
    am, ar = e.load_assets(merged_pack.bytes()), e.load_assets(RIG_PACK)
    check(sorted(ar.rigs) == ["robot"], "the rig loads from the pack, with its meshes")
    e.frame.eye, e.frame.pitch = (3.0, 2.5, 4.5), -0.35
    e.frame.yaw = math.atan2(-3.0, -3.0)
    world = e.world

    def world_shot():
        for _ in range(2):
            e.poll()
            e.end_frame()
        path = os.path.join(tmp, "w.png")
        e.screenshot(path, scene_only=True)
        return open(path, "rb").read()

    node = world.spawn(am.meshes["m"], position=(0, 0, 0))
    want = world_shot()
    node.destroy()
    robot = world.spawn_rig(ar.rigs["robot"], position=(0, 0, 0))
    got = world_shot()
    check(got == want, "a spawned rig at rest draws the same pixels as the merged mesh (rotations and scale baked)")
    hand_at = robot.bone("hand").world_position
    check(near3(hand_at, (0, 1, -2)), f"the empty node's bone sits where glTF puts the node ({hand_at})")
    robot.bone("arm").yaw = 0.5
    check(not near3(robot.bone("hand").world_position, hand_at), "turning a bone moves its children")
    robot.destroy()

# ---- alia assets --------------------------------------------------------------------------------------------------
with tempfile.TemporaryDirectory() as root:
    os.makedirs(os.path.join(root, "pipeline", "models"))
    os.makedirs(os.path.join(root, "pipeline", "textures"))
    with open(os.path.join(root, "pipeline", "models", "crate.glb"), "wb") as f:
        f.write(GLB)
    with open(os.path.join(root, "pipeline", "textures", "floor.png"), "wb") as f:
        f.write(QUAD4)
    with open(os.path.join(root, "pipeline", "build.py"), "w") as f:
        f.write('''
def build(ctx):
    src = "pipeline/textures/floor.png"
    if ctx.stale([src], ["parts.json"]):
        w, h, rgba = ctx.read_png(f"{ctx.root}/{src}")
        ctx.write("parts.json", '{"w": %d, "h": %d}' % (w, h))
        if not ctx.check:
            open(f"{ctx.root}/built.txt", "a").write("x")
''')
    with open(os.path.join(root, "alia.toml"), "w") as f:
        f.write('''[game]
name = "t"
[assets]
build = "pipeline/build.py:build"
[[assets.pack]]
out = "assets/props.apak"
glb = ["pipeline/models/*.glb"]
png = ["pipeline/textures/*.png"]
options = { mipmaps = true }
[assets.pack.files."pipeline/textures/floor.png"]
wrap = "repeat"
''')
    run = lambda *args: alia_assets.main(["--root", root, *args])
    pack_path = os.path.join(root, "assets", "props.apak")
    check(run("--check") == 1, "--check before any build: stale")
    check(run() == 0 and os.path.isfile(pack_path) and os.path.isfile(os.path.join(root, "assets", "parts.json")),
          "alia assets builds the pack and the builder's file")
    first = open(pack_path, "rb").read()
    import alia_pack
    entries = alia_pack.read(first)
    check((alia_pack.TEXTURE, "floor") in entries and entries[(alia_pack.TEXTURE, "floor")][5] == 6
          and (alia_pack.MESH, "crate") in entries, "the pack: the glb (prefix = file name) and the png, with its options")
    mtime = os.path.getmtime(pack_path)
    check(run() == 0 and os.path.getmtime(pack_path) == mtime and open(os.path.join(root, "built.txt")).read() == "x",
          "nothing changed: nothing built again (pack untouched, the builder's stale() is False)")
    check(run("--check") == 0, "--check after a build: up to date")
    with open(os.path.join(root, "pipeline", "textures", "floor.png"), "wb") as f:
        f.write(LEAF)
    check(run("--check") == 1, "--check after a source changed: stale")
    check(run() == 0 and open(pack_path, "rb").read() != first and open(os.path.join(root, "built.txt")).read() == "xx",
          "a source changed: the pack and the builder's output made again")
    check(run("--force") == 0 and open(os.path.join(root, "built.txt")).read() == "xxx", "--force builds everything")
    stamp = json.load(open(os.path.join(root, "assets", ".alia-assets.json")))
    check(sorted(stamp["outputs"]) == ["assets/parts.json", "assets/props.apak"], "the stamp file lists every output")
    with open(os.path.join(root, "alia.toml"), "a") as f:
        f.write('bogus = 1\n')
    check(run() == 1, "an unknown key in [[assets.pack]] is an error")

# ---- alia assets: rig option, a plugin's builder, budgets -------------------------------------------------------
with tempfile.TemporaryDirectory() as root:
    for d in ("pipeline/models", "pipeline/textures", "plugins/face/pipeline", "plugins/face/alia_face"):
        os.makedirs(os.path.join(root, d))
    with open(os.path.join(root, "pipeline", "models", "robot.glb"), "wb") as f:
        f.write(RIG_GLB)
    with open(os.path.join(root, "pipeline", "textures", "floor.png"), "wb") as f:
        f.write(QUAD4)
    with open(os.path.join(root, "plugins", "face", "plugin.toml"), "w") as f:
        f.write('[plugin]\nname = "face"\npackage = "alia_face"\nversion = "0.1.0"\nengine = ">=0.1"\n'
                '[pipeline]\nbuild = "pipeline/parts.py:build"\noptions = { size = 7 }\n')
    with open(os.path.join(root, "plugins", "face", "pipeline", "parts.py"), "w") as f:
        f.write('''
import os
def build(ctx):
    assert ctx.plugin and ctx.sources.endswith(os.path.join("face", "pipeline")), ctx.sources
    if ctx.stale(["plugins/face/pipeline/parts.py"], ["parts.json"]):
        ctx.write("parts.json", '{"size": %d}' % ctx.options["size"])
        p = ctx.writer()
        ctx.add_png(p, f"{ctx.root}/pipeline/textures/floor.png", name="eye")
        ctx.write_pack("eyes.apak", p)
''')
    toml = '''[game]
name = "t"
[assets]
plugins = ["face"]
[[assets.pack]]
out = "assets/robot.apak"
glb = ["pipeline/models/*.glb"]
options = { rig = "robot", compress = "etc2" }
png = ["pipeline/textures/*.png"]
'''
    with open(os.path.join(root, "alia.toml"), "w") as f:
        f.write(toml)
    run = lambda *args: alia_assets.main(["--root", root, *args])
    check(run() == 0, "alia assets with a rig option and a plugin's builder")
    entries = alia_pack.read(open(os.path.join(root, "assets", "robot.apak"), "rb").read())
    check((alia_pack.RIG, "robot") in entries, "rig = \"robot\" in a pack's options: the glb's rig is in the pack")
    plugin_out = os.path.join(root, "plugins", "face", "alia_face", "assets")
    check(json.load(open(os.path.join(plugin_out, "parts.json"))) == {"size": 7}
          and os.path.isfile(os.path.join(plugin_out, "eyes.apak")),
          "a plugin's builder writes into its package's assets/, with its [pipeline.options]")
    stamp = json.load(open(os.path.join(root, "assets", ".alia-assets.json")))["outputs"]
    check("plugins/face/alia_face/assets/parts.json" in stamp, "the plugin's outputs are in the project's stamp file")
    check(run("--check") == 0, "--check: the plugin's outputs are up to date too")
    plugin_toml = open(os.path.join(root, "plugins", "face", "plugin.toml")).read()
    with open(os.path.join(root, "plugins", "face", "plugin.toml"), "w") as f:
        f.write(plugin_toml.replace("size = 7", "size = 8"))
    check(run("--check") == 1, "--check: the plugin's options changed, its output is stale")
    check(run() == 0 and json.load(open(os.path.join(plugin_out, "parts.json"))) == {"size": 8},
          "... and alia assets makes it again (options are part of a builder's key)")
    with open(os.path.join(root, "alia.toml"), "w") as f:
        f.write(toml.replace('plugins = ["face"]\n', ""))
    os.remove(os.path.join(plugin_out, "parts.json"))
    check(run() == 0 and not os.path.exists(os.path.join(plugin_out, "parts.json")),
          "a project that doesn't list the plugin in [assets] plugins doesn't run its builder (a game using it)")
    with open(os.path.join(root, "alia.toml"), "w") as f:
        f.write(toml.replace('"face"', '"nope"'))
    check(run() == 1, "[assets] plugins naming no plugin of the project: an error")
    with open(os.path.join(root, "plugins", "face", "plugin.toml"), "w") as f:
        f.write('[plugin]\nname = "face"\npackage = "alia_face"\n')
    with open(os.path.join(root, "alia.toml"), "w") as f:
        f.write(toml)
    check(run() == 1, "a listed plugin without [pipeline] build: an error")
    with open(os.path.join(root, "alia.toml"), "w") as f:
        f.write(toml.replace('plugins = ["face"]\n', "frobnicate = 1\n"))
    check(run() == 1, "an unknown key in [assets]: an error")

    # budgets: the counts, the report under --check, --strict
    with open(os.path.join(root, "alia.toml"), "w") as f:
        f.write(toml.replace('plugins = ["face"]\n', ""))
    b = alia_assets.Builder(root, check=True).run()
    stats = alia_assets.pack_stats(open(os.path.join(root, "assets", "robot.apak"), "rb").read())
    tris = {m["name"]: m["triangles"] for m in stats["meshes"]}
    check(tris == {"robot/body": 12, "robot/arm": 12, "robot/body.2": 12} and stats["rigs"] == 1,
          f"pack_stats: each mesh's triangles, the rigs ({tris})")
    floor = [t for t in stats["textures"] if t["name"] == "floor"][0]
    check(floor["format"] == "etc2" and floor["gpu_bytes"] == 8, f"an ETC2 texture counts its blocks ({floor})")
    check(any("texture memory, all packs" in line for line in b.budget_lines) and not b.over,
          f"within budget: a report, nothing over ({b.budget_lines})")
    with open(os.path.join(root, "alia.toml"), "w") as f:
        f.write(toml.replace('plugins = ["face"]\n', "") + "[assets.budget]\ntriangles = 10\ntexture_side = 1\n")
    b = alia_assets.Builder(root, check=True).run()
    check(len(b.over) == 4 and all("budget" in o for o in b.over),
          f"over budget: three meshes over 10 triangles, a texture over 1 a side ({b.over})")
    check(run("--check") == 0 and run("--check", "--strict") == 1, "over budget: a warning, a failure with --strict")
    with open(os.path.join(root, "alia.toml"), "a") as f:
        f.write("tris = 1\n")
    check(run() == 1, "an unknown key in [assets.budget]: an error")
    big = PackWriter()
    big.add_texture("big", rgba_png(4096, 8, lambda x, y: (1, 2, 3, 255)), mipmaps=True)
    t = alia_assets.pack_stats(big.bytes())["textures"][0]
    check(t["gpu_bytes"] == 2048 * 4 * 4 * 4 // 3, f"a PNG counts as RGBA8 (+1/3 mipmaps), over 2048 shrunk ({t})")
    if ae is not None:
        a = e.load_assets(big.bytes())
        check(a.textures["big"].gpu_bytes == t["gpu_bytes"], "... the same as the engine's Texture.gpu_bytes")
        a = e.load_assets(open(os.path.join(root, "assets", "robot.apak"), "rb").read())
        check(a.textures["floor"].gpu_bytes == floor["gpu_bytes"], "ETC2: the same as the engine's Texture.gpu_bytes")

# ---- max_size, JPEG (alia_engine's decoder and box filter) -------------------------------------------------------
JPEG = __import__("base64").b64decode("/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAMCAgMCAgMDAwMEAwMEBQgFBQQEBQoHBwYIDAoMDAsKCwsNDhIQDQ4RDgsLEBYQERMUFRUVDA8XGBYUGBIUFRT/2wBDAQMEBAUEBQkFBQkUDQsNFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBT/wAARCAAQACADASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwDxSiiivzc/tU8vooor/R0/gc//2Q==")   # 32 x 16: red left half, blue right (PIL, quality 90)
if ae is not None:
    import alia_pack
    w_, h_, px_ = alia_import.decode_image(JPEG)
    left, right = px(px_, w_, 4, 8), px(px_, w_, 28, 8)
    check((w_, h_) == (32, 16) and near(left, (200, 40, 40), 8) and near(right, (40, 40, 200), 8),
          f"decode_image: a JPEG through the engine's decoder ({left} {right})")
    w_, h_, px_ = alia_import.decode_image(JPEG, max_size=8)
    check((w_, h_) == (8, 4) and near(px(px_, w_, 0, 0), (200, 40, 40), 8), f"decode_image(max_size=8): 8 x 4 ({w_} {h_})")
    quads = rgba_png(64, 32, lambda x, y: [(255, 0, 0, 255), (0, 255, 0, 255), (0, 0, 255, 255), (255, 255, 255, 255)]
                     [(y // 16) * 2 + x // 32])
    wp = PackWriter()
    alia_import.add_png(wp, quads, name="small", max_size=16)
    alia_import.add_png(wp, quads, name="kept", max_size=64)
    alia_import.add_png(wp, JPEG, name="jpeg_etc2", compress="etc2")
    alia_import.add_png(wp, JPEG, name="jpeg_small", max_size=16)
    ent = alia_pack.read(wp.bytes())
    small = ent[(alia_pack.TEXTURE, "small")]
    sw, sh, sfmt = struct.unpack_from("<HHB", small)
    check((sw, sh, sfmt) == (16, 8, 0), f"add_png(max_size=16): a 64 x 32 PNG stored as a 16 x 8 PNG ({sw} {sh} {sfmt})")
    w_, h_, px_ = read_png(small[12:])
    check(px(px_, w_, 0, 0)[:3] == (255, 0, 0) and px(px_, w_, 15, 7)[:3] == (255, 255, 255),
          "... its pixels averaged from the source (each quarter its own colour)")
    check(ent[(alia_pack.TEXTURE, "kept")][12:] == quads, "an image within max_size is stored as it was (the same bytes)")
    check(struct.unpack_from("<HHB", ent[(alia_pack.TEXTURE, "jpeg_etc2")]) == (32, 16, 1),
          "a JPEG with compress='etc2': decoded and compressed (it was refused before)")
    check(struct.unpack_from("<HHB", ent[(alia_pack.TEXTURE, "jpeg_small")]) == (16, 8, 0),
          "a JPEG over max_size: scaled and stored as PNG")
    check(raises(lambda: alia_import.add_png(PackWriter(), quads, name="x", max_size=0), "max_size"),
          "max_size 0: an error")
    big = Gltf()
    big_tex = big.image(quads, "quads")
    big.node(mesh=big.mesh([big.prim(QUAD_P, QUAD_I, big.material(name="m", pbrMetallicRoughness={
        "baseColorTexture": {"index": big_tex}}), uv=QUAD_UV)]))
    wg = PackWriter()
    import_glb(wg, big.glb(), prefix="g", max_size=32)
    gw = struct.unpack_from("<HH", alia_pack.read(wg.bytes())[(alia_pack.TEXTURE, "g/quads")])
    check(gw == (32, 16), f"import_glb(max_size=32): the glTF's texture scaled ({gw})")
    t = e.load_assets(wp.bytes()).textures
    check((t["small"].width, t["jpeg_etc2"].format) == (16, "etc2"), "the engine loads them: the scaled size, ETC2")
    with tempfile.TemporaryDirectory() as root:
        os.makedirs(os.path.join(root, "pipeline"))
        open(os.path.join(root, "pipeline", "photo.jpg"), "wb").write(JPEG)
        open(os.path.join(root, "alia.toml"), "w").write(
            '[game]\nname = "t"\n[[assets.pack]]\nout = "assets/p.apak"\npng = ["pipeline/*.jpg"]\n'
            'options = { max_size = 16, compress = "etc2" }\n')
        check(alia_assets.main(["--root", root]) == 0 and struct.unpack_from("<HHB", alia_pack.read(open(
            os.path.join(root, "assets", "p.apak"), "rb").read())[(alia_pack.TEXTURE, "photo")]) == (16, 8, 1),
            "alia assets: max_size and compress for a JPEG")


# ---- an emissive texture: added to the base colour texture (the engine has no emissive maps) -----------------------
g = Gltf()
base = g.image(rgba_png(2, 1, lambda x, y: (40, 40, 60, 200)), "base")
glowing = g.image(rgba_png(1, 1, lambda x, y: (200, 180, 0, 255)), "glass")  # another size: sampled nearest
lit = g.material(name="lamp", emissiveFactor=[1, 0.5, 1], extensions={"KHR_materials_emissive_strength": {"emissiveStrength": 1.0}},
                 emissiveTexture={"index": glowing}, pbrMetallicRoughness={"baseColorTexture": {"index": base}})
g.node(name="lamp", mesh=g.mesh([g.prim(QUAD_P, QUAD_I, lit, uv=QUAD_UV)]))
warn, pw = [], PackWriter()
got = import_glb(pw, g.glb(), prefix="l", warnings=warn)
check(got["textures"] == ["l/base+emissive"] and not any("emissive" in x for x in warn),
      f"an emissive texture is carried over, baked into the base colour ({got['textures']} {warn})")
import alia_import  # noqa: E402
w_, h_, px = read_png(alia_import._bake_emissive(rgba_png(2, 1, lambda x, y: (40, 40, 60, 200)),
                                                 rgba_png(1, 1, lambda x, y: (200, 180, 0, 255)), (1, 0.5, 1), None, "t"))
check((w_, h_) == (2, 1) and px[:4] == bytes([240, 130, 60, 200]) and px[4:] == px[:4],
      f"baked: base + emissive x factor, clamped, the base's size and alpha ({list(px)})")

sys.exit(1 if failures else 0)
