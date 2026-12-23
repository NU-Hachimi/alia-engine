"""ETC2 textures (docs/textures.md T3c): alia_engine.encode_etc2 (sizes, RGB or RGBA by alpha, mip levels), packs with
compressed textures (PackWriter.add_compressed_texture, alia_import's compress='etc2' on add_png and add_atlas),
the engine uploading them as they are: drawn the right way up and round, close to the source colours, cutout from
the EAC alpha, mipmapped, odd sizes; Texture.format and gpu_bytes; what is refused (bad levels, updates)."""

import os
import struct
import sys
import tempfile

import alia_engine as ae
import alia_kit as kit

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "tools"))
import alia_import  # noqa: E402
from alia_pack import PackError, PackWriter  # noqa: E402
from png_pixels import near, pixels  # noqa: E402

failures = 0


def check(ok, what):
    global failures
    print(("ok   " if ok else "FAIL ") + what)
    failures += not ok


def rgba(w, h, fn):
    return bytes(b for y in range(h) for x in range(w) for b in fn(x, y))


RED, GREEN, BLUE, WHITE, BLACK = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255), (0, 0, 0)


def quadrants(w, h, alpha_right_bottom=255):
    """Red top-left, green top-right, blue bottom-left, white bottom-right (that one with the given alpha)."""
    def px(x, y):
        k = (y >= h // 2) * 2 + (x >= w // 2)
        return [RED, GREEN, BLUE, WHITE][k] + ((alpha_right_bottom if k == 3 else 255),)
    return rgba(w, h, px)


# ---- the encoder ----
fmt, levels = ae.encode_etc2(16, 16, quadrants(16, 16))
check(fmt == "etc2" and len(levels) == 1 and len(levels[0]) == 16 * 8, f"opaque 16x16: etc2, one level of 16 blocks x 8 bytes")
fmt, levels = ae.encode_etc2(16, 16, quadrants(16, 16, 0))
check(fmt == "etc2a" and len(levels[0]) == 16 * 16, "any pixel less than opaque: etc2a, 16 bytes a block")
fmt, levels = ae.encode_etc2(16, 16, quadrants(16, 16, 0), alpha=False)
check(fmt == "etc2", "alpha=False forces RGB")
fmt, levels = ae.encode_etc2(10, 6, quadrants(10, 6), mipmaps=True)
sizes = [len(l) for l in levels]
check(sizes == [3 * 2 * 8, 2 * 1 * 8, 1 * 8, 8], f"10x6 with mipmaps: 10x6, 5x3, 2x1, 1x1, partial blocks whole ({sizes})")
check(ae.encode_etc2(16, 16, quadrants(16, 16)) == ae.encode_etc2(16, 16, quadrants(16, 16)), "the same image, the same bytes")
try:
    ae.encode_etc2(4, 4, b"\0" * 10)
    check(False, "the wrong number of bytes raises")
except ValueError:
    check(True, "the wrong number of bytes raises")

# ---- the pack writer ----
w = PackWriter()
for bad, what in (({"format": "bc7"}, "an unknown format"), ({"levels": [b"\0" * 8, b"\0" * 8]}, "the wrong number of levels"),
                  ({"levels": [b"\0" * 9]}, "a level of the wrong size"), ({"width": 4096}, "more than 2048")):
    args = {"width": 4, "height": 4, "format": "etc2", "levels": [b"\0" * 8]} | bad
    try:
        w.add_compressed_texture("t", **args)
        check(False, f"add_compressed_texture: {what} raises")
    except PackError:
        check(True, f"add_compressed_texture: {what} raises")

with tempfile.TemporaryDirectory() as tmp:
    e = ae.Engine(headless=True, size=(640, 360))
    e.frame.sky_top = e.frame.sky_horizon = 0x000000
    e.frame.fog_steps = 0
    cam = e.world.camera
    cam.position, cam.yaw, cam.pitch = (0.0, 0.0, 0.0), 0.0, 0.0

    def shot(*draws):
        for _ in range(2):
            e.poll()
            for mesh, model in draws:
                e.draw(mesh, model)
            e.end_frame()
        path = os.path.join(tmp, "t.png")
        e.screenshot(path, scene_only=True)
        return pixels(path)

    at = lambda x, y, z, s=1.0: [s, 0, 0, x, 0, s, 0, y, 0, 0, s, z]  # noqa: E731

    def quad_of(tex, **kw):
        mat = e.create_material(ae.Material(shading=ae.Shading.UNLIT, color=ae.ColorSource.TEXTURE, texture=tex, **kw))
        return e.create_mesh(kit.quad(2, 2, mat))

    def corners(px):
        return px(260, 120), px(380, 120), px(260, 240), px(380, 240)

    pw = PackWriter()
    alia_import.add_png(pw, alia_import.write_png(16, 16, quadrants(16, 16)), name="quad", compress="etc2")
    # 10x6: partial blocks at the right and the top; its colours change on block lines (inside a 4x4 block ETC2
    # blends a hard edge between two colours: that's the format, not the layout)
    odd = rgba(10, 6, lambda x, y: [RED, GREEN, BLUE, WHITE][(y >= 2) * 2 + (x >= 8)] + (255,))
    alia_import.add_png(pw, alia_import.write_png(10, 6, odd), name="odd", compress="etc2", mipmaps=True)
    alia_import.add_png(pw, alia_import.write_png(16, 16, quadrants(16, 16, 0)), name="cut", compress="etc2")
    alia_import.add_png(pw, alia_import.write_png(16, 16, quadrants(16, 16)), name="plain")
    uv = alia_import.add_atlas(pw, "atlas", {"r": (5, 5, rgba(5, 5, lambda x, y: RED + (255,))),
                                             "g": (5, 5, rgba(5, 5, lambda x, y: GREEN + (255,)))}, compress="etc2")
    pack = pw.bytes()
    assets = e.load_assets(pack)
    tex = assets.textures
    check(tex["quad"].format == "etc2" and tex["cut"].format == "etc2a" and tex["plain"].format == "rgba8",
          f"Texture.format ({tex['quad'].format} {tex['cut'].format} {tex['plain'].format})")
    check(tex["quad"].gpu_bytes == 128 and tex["cut"].gpu_bytes == 256 and tex["plain"].gpu_bytes == 16 * 16 * 4,
          f"gpu_bytes: an eighth / a quarter of RGBA8 ({tex['quad'].gpu_bytes} {tex['cut'].gpu_bytes} {tex['plain'].gpu_bytes})")
    check(tex["odd"].gpu_bytes == 48 + 16 + 8 + 8 and (tex["odd"].width, tex["odd"].height) == (10, 6),
          f"10x6 with mipmaps: every level counted ({tex['odd'].gpu_bytes})")

    c = corners(shot((quad_of(tex["quad"]), at(0, 0, 2))))
    check(all(near(a, b, 8) for a, b in zip(c, (RED, GREEN, BLUE, WHITE))), f"ETC2: the right way up and round, close to the source {c}")
    px = shot((quad_of(tex["odd"]), at(0, 0, 2)))
    on = lambda u, v: px(int(112 + 416 * u / 10), int(-28 + 416 * v / 6))  # noqa: E731  (the 2 m quad: 416 px)
    c = [on(4, 1), on(9, 1), on(4, 4.5), on(9, 4.5)]
    check(all(near(a, b, 8) for a, b in zip(c, (RED, GREEN, BLUE, WHITE))), f"10x6 (partial blocks): each region its colour {c}")
    back = e.create_mesh(kit.quad(4, 4, e.create_material(ae.Material(shading=ae.Shading.UNLIT, palette_index=4))))
    c = corners(shot((back, at(0, 0, 3)), (quad_of(tex["cut"], alpha_mode=ae.AlphaMode.CUTOUT), at(0, 0, 2))))
    check(near(c[0], RED, 8) and not near(c[3], WHITE, 40), f"etc2a: the clear quarter cut out {c}")
    far = shot((quad_of(tex["odd"]), at(0, 0, 60)))(320, 180)
    check(far != BLACK, f"mipmapped far away: drawn ({far})")

    # atlas: regions in whole 4x4 blocks, each region its own colour
    r0, g0 = uv["r"], uv["g"]
    regions = tex["atlas"].regions
    check(abs(regions["r"][0] - r0[0]) < 1e-6 and tex["atlas"].format == "etc2", "a compressed atlas keeps its regions")
    aw = tex["atlas"].width
    xs = sorted({round(r[0] * aw) - 1 for r in uv.values()})  # cells start one padding pixel before the image
    check(all(x % 4 == 0 for x in xs), f"compressed atlas: each image's cell starts on a block ({xs})")
    for name, colour in (("r", RED), ("g", GREEN)):
        mat = e.create_material(ae.Material(shading=ae.Shading.UNLIT, color=ae.ColorSource.TEXTURE, texture=tex["atlas"],
                                            uv_rect=regions[name]))
        px = shot((e.create_mesh(kit.quad(2, 2, mat)), at(0, 0, 2)))
        got = [px(x, y) for x, y in ((180, 60), (460, 300), (320, 180))]
        check(all(near(g, colour, 10) for g in got), f"atlas region {name}: its colour to the edges, no neighbour bleeding ({got})")

    try:
        tex["quad"].update(bytes(16 * 16 * 4))
        check(False, "update() on a compressed texture raises")
    except ValueError as err:
        check("compressed" in str(err), f"update() on a compressed texture raises ({err})")

    # a damaged pack: a level of the wrong size is refused, nothing left behind
    w2 = PackWriter()
    w2.add_compressed_texture("t", 8, 8, "etc2", [bytes(32)])
    good = w2.bytes()
    i = good.find(struct.pack("<BI", 1, 32))
    broken = good[:i] + struct.pack("<BI", 1, 31) + good[i + 5:]
    try:
        e.load_assets(broken)
        check(False, "a pack with a bad ETC2 level is refused")
    except (ValueError, RuntimeError) as err:
        check("ETC2" in str(err), f"a pack with a bad ETC2 level is refused ({err})")
    e.close()

# ---- alia assets: options = { compress = "etc2" } ----
import alia_assets  # noqa: E402
import alia_pack  # noqa: E402

root = tempfile.mkdtemp()
os.makedirs(os.path.join(root, "pipeline", "ui"))
for name in ("a", "b"):
    with open(os.path.join(root, "pipeline", "ui", f"{name}.png"), "wb") as f:
        f.write(alia_import.write_png(8, 8, quadrants(8, 8)))
with open(os.path.join(root, "alia.toml"), "w") as f:
    f.write("""[game]
name = "t"
[[assets.pack]]
out = "assets/t.apak"
png = ["pipeline/ui/a.png"]
atlas = { ui = ["pipeline/ui/*.png"] }
options = { compress = "etc2", mipmaps = true }
""")
check(alia_assets.main(["--root", root]) == 0, "alia assets with compress = 'etc2'")
got = alia_pack.read(open(os.path.join(root, "assets", "t.apak"), "rb").read())
formats = sorted(payload[4] for (kind, _), payload in got.items() if kind == alia_pack.TEXTURE)
check(formats == [1, 1], f"... its PNG and its atlas stored as ETC2 (format values {formats})")

if failures:
    print(f"{failures} failed")
sys.exit(1 if failures else 0)
