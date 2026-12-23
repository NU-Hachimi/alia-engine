"""Billboards and sprites (docs/textures.md T3d, HD-2D): upright and full billboards turn a +Z-facing sprite to the
camera (the picture the right way round, from any yaw); upright stays vertical when the camera looks down, full
lies in the view's plane and spins; a per-instance uv_rect (draw, Node.uv_rect) picks an atlas frame, in single
and instanced draws; particles as billboards; alia_kit's sprite, frames and Flipbook. Then AlphaMode.ADD (glows):
added to what's behind in any order, depth-tested, instanced, fading to nothing, in packs; kit.glow_texture."""

import math
import os
import sys
import tempfile

import alia_engine as ae
import alia_kit as kit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
from png_pixels import near, pixels  # noqa: E402
from alia_pack import PackWriter  # noqa: E402

failures = 0


def check(ok, what):
    global failures
    print(("ok   " if ok else "FAIL ") + what)
    failures += not ok


def rgba(w, h, fn):
    return bytes(b for y in range(h) for x in range(w) for b in fn(x, y))


RED, GREEN, BLUE, WHITE, BLACK = (255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255), (0, 0, 0)
PAL_RED, PAL_GREEN = (220, 60, 50), (50, 140, 70)  # the default palette's RED and GREEN
# 2x2: red top-left, green top-right, blue bottom-left, white bottom-right
QUAD4 = rgba(2, 2, lambda x, y: [RED, GREEN, BLUE, WHITE][y * 2 + x] + (255,))

# ---- alia_kit: no engine needed ----
s = kit.sprite(1.0, 2.0, 7, pivot=(0.5, 0.0))
check(s is not None, "kit.sprite builds a mesh")
regions = {"coin10": (0.5, 0, 0.6, 0.1), "coin2": (0.2, 0, 0.3, 0.1), "coin0": (0, 0, 0.1, 0.1), "spark": (0.9, 0.9, 1, 1),
           "coinx": (0, 0, 1, 1)}
fr = kit.frames(regions, "coin")
check(fr == [(0, 0, 0.1, 0.1), (0.2, 0, 0.3, 0.1), (0.5, 0, 0.6, 0.1)], f"kit.frames: by number, not by name ({fr})")
book = kit.Flipbook(fr, fps=10)
check(book.frame == 0 and book.rect == fr[0], "Flipbook starts on frame 0")
book.update(0.15)
check(book.frame == 1, f"Flipbook: 0.15 s at 10 fps is frame 1 ({book.frame})")
book.update(0.2)
check(book.frame == 0 and not book.done, "Flipbook loops")
once = kit.Flipbook(fr, fps=10, loop=False)
once.update(1.0)
check(once.frame == 2 and once.done, "Flipbook(loop=False) holds the last frame, done")
check(kit.Flipbook(fr, fps=10, offset=2).frame == 2, "Flipbook offset: frames in")
try:
    kit.Flipbook([])
    check(False, "Flipbook([]) raises")
except ValueError:
    check(True, "Flipbook([]) raises")

with tempfile.TemporaryDirectory() as tmp:
    e = ae.Engine(headless=True, size=(640, 360))
    e.frame.sky_top = e.frame.sky_horizon = 0x000000
    e.frame.fog_steps = 0
    w = e.world
    cam = w.camera
    cam.fov_x = math.radians(75)

    def look(position, yaw, pitch=0.0):
        cam.position, cam.yaw, cam.pitch = position, yaw, pitch
        cam.teleport()

    def shot(*draws, steps=0):
        for _ in range(2):
            e.poll()
            for _ in range(steps):
                w.begin_step()
                w.end_step(1 / 60)
            for mesh, model, kw in draws:
                e.draw(mesh, model, **kw)
            e.end_frame()
        path = os.path.join(tmp, "t.png")
        e.screenshot(path, scene_only=True)
        return pixels(path)

    def corners(px):
        return px(260, 120), px(380, 120), px(260, 240), px(380, 240)

    def right_way(px):
        tl, tr, bl, br = corners(px)
        return near(tl, RED) and near(tr, GREEN) and near(bl, BLUE) and near(br, WHITE)

    at = lambda x, y, z, s=1.0: [s, 0, 0, x, 0, s, 0, y, 0, 0, s, z]  # noqa: E731
    tex = e.create_texture(2, 2, QUAD4)
    mat = e.create_material(ae.Material(shading=ae.Shading.UNLIT, color=ae.ColorSource.TEXTURE, texture=tex))
    sp = e.create_mesh(kit.sprite(2, 2, mat, pivot=(0.5, 0.5)))  # faces +Z: its back is to a camera looking +Z

    # draw(): the sprite faces +Z, the camera looks +Z: one-sided, it isn't drawn; as a billboard it turns round
    look((0.0, 0.0, 0.0), 0.0)
    px = shot((sp, at(0, 0, 2), {}))
    check(px(320, 180) == BLACK, f"a sprite facing away isn't drawn ({px(320, 180)})")
    for mode in ("upright", "full"):
        px = shot((sp, at(0, 0, 2), {"billboard": mode}))
        check(right_way(px), f"billboard={mode!r}: turned to the camera, the right way up and round {corners(px)}")
    look((0.0, 0.0, 0.0), math.pi / 2)  # looking +X
    px = shot((sp, at(2, 0, 0), {"billboard": "upright"}))
    check(right_way(px), f"upright from yaw 90 degrees: the same picture {corners(px)}")
    look((0.0, 0.0, 0.0), -2.3)
    px = shot((sp, at(2 * math.sin(-2.3), 0, 2 * math.cos(-2.3)), {"billboard": "full"}))
    check(right_way(px), f"full from yaw -132 degrees: the same picture {corners(px)}")
    try:
        e.draw(sp, at(0, 0, 2), billboard="sideways")
        check(False, "billboard='sideways' raises")
    except ValueError:
        check(True, "billboard='sideways' raises")

    # full spins in the view's plane: half a turn puts the bottom-right (white) at the top-left
    look((0.0, 0.0, 0.0), 0.0)
    px = shot((sp, at(0, 0, 2), {"billboard": "full", "spin": math.pi}))
    check(near(px(260, 120), WHITE) and near(px(380, 240), RED), f"full, spin pi: half a turn {corners(px)}")

    # looking 45 degrees down: full lies in the view's plane (as tall as facing), upright stays vertical (shorter)
    small = e.create_mesh(kit.sprite(1, 1, mat, pivot=(0.5, 0.5)))
    look((0.0, 2.0, 0.0), 0.0, -math.pi / 4)

    def height(px):
        return sum(px(320, y) != BLACK for y in range(360))

    hf = height(shot((small, at(0, 0, 2), {"billboard": "full"})))
    hu = height(shot((small, at(0, 0, 2), {"billboard": "upright"})))
    check(hf > 1.25 * hu > 0, f"looking down: full {hf} px tall, upright foreshortened {hu} px")

    # a scale on the model survives the turn
    look((0.0, 0.0, 0.0), 0.0)
    h1 = height(shot((small, at(0, 0, 3), {"billboard": "upright"})))
    h2 = height(shot((small, at(0, 0, 3, 2.0), {"billboard": "upright"})))
    check(abs(h2 - 2 * h1) <= 3, f"the model's scale is kept ({h1} px, scale 2: {h2} px)")

    # uv_rect per draw: one frame of the sheet, without a material each
    px = shot((sp, at(0, 0, 2), {"billboard": "upright", "uv_rect": (0.5, 0.0, 1.0, 0.5)}))
    check(all(near(c, GREEN) for c in corners(px)), f"draw(uv_rect=): the top-right quarter fills it {corners(px)}")
    # two draws of one mesh: one instanced draw, each instance its own frame
    two = ((sp, at(0.6, 0, 3, 0.5), {"billboard": "upright", "uv_rect": (0.5, 0.0, 1.0, 0.5)}),
           (sp, at(-0.6, 0, 3, 0.5), {"billboard": "upright", "uv_rect": (0.0, 0.5, 0.5, 1.0)}))
    px = shot(*two)
    draws_two = e.stats["draws"]
    shot(two[0])
    draws_one = e.stats["draws"]
    check(near(px(250, 180), GREEN) and near(px(390, 180), BLUE),
          f"instanced: each instance its own uv_rect ({px(250, 180)} {px(390, 180)})")
    check(draws_two == draws_one, f"... in one draw ({draws_two} draws for two, {draws_one} for one)")
    px = shot((sp, at(0.6, 0, 3, 0.5), {"billboard": "upright"}), (sp, at(-0.6, 0, 3, 0.5), {"billboard": "upright"}))
    check(near(px(220, 150), RED) and near(px(420, 210), WHITE), "instanced without uv_rect: the material's (all of it)")

    # world nodes: Node.billboard and Node.uv_rect
    n = w.spawn(sp, position=(0.0, 0.0, 2.0))
    check(n.billboard == "none" and n.uv_rect is None, f"a node: billboard 'none', uv_rect None ({n.billboard} {n.uv_rect})")
    px = shot()
    check(px(320, 180) == BLACK, "a node facing away isn't drawn")
    n.billboard = "upright"
    px = shot()
    check(n.billboard == "upright" and right_way(px), f"Node.billboard = 'upright' {corners(px)}")
    n.uv_rect = (0.0, 0.5, 0.5, 1.0)
    px = shot()
    check(all(near(c, BLUE) for c in corners(px)) and all(abs(a - b) < 1e-6 for a, b in zip(n.uv_rect, (0, 0.5, 0.5, 1))),
          f"Node.uv_rect: the bottom-left quarter {corners(px)}")
    n.uv_rect = None
    px = shot()
    check(right_way(px) and n.uv_rect is None, "Node.uv_rect = None: the material's again")
    n.destroy()
    m = w.spawn(sp, position=(0.0, 0.0, 2.0), billboard="full", uv_rect=(0.5, 0.5, 1.0, 1.0))
    px = shot()
    check(m.billboard == "full" and all(near(c, WHITE) for c in corners(px)), "spawn(billboard=, uv_rect=)")
    m.roll = math.pi  # a full billboard node's roll is its spin
    px = shot()
    m.uv_rect = None
    px = shot()
    check(near(px(260, 120), WHITE) and near(px(380, 240), RED), f"a full billboard node spins with its roll {corners(px)}")
    m.destroy()

    # particles: full billboards (each its own spin); without, the sprite's back is to the camera
    flat = e.particles(sp, lifetime=1.0, speed=0.0, size=1.0, gravity=0.0, max_particles=4)
    faced = e.particles(sp, lifetime=1.0, speed=0.0, size=1.0, gravity=0.0, max_particles=4, billboard="full")
    for fx, want, what in ((flat, False, "particles without billboard: facing away, not drawn"),
                           (faced, True, "particles, billboard='full': turned to the camera")):
        em = w.spawn_emitter(fx, position=(0.0, 0.0, 2.0))
        em.burst(1)
        px = shot(steps=1)
        check((px(320, 180) != BLACK) == want, f"{what} ({px(320, 180)})")
        em.destroy()
        shot(steps=90)  # let it go: the next one starts with an empty view
    # ---- AlphaMode.ADD: colour x alpha x opacity added to what's behind ----
    M, T = ae.Material, ae.ColorSource.TEXTURE
    look((0.0, 0.0, 0.0), 0.0)
    solid = lambda rgba: e.create_texture(1, 1, bytes(rgba))  # noqa: E731
    back = e.create_mesh(kit.quad(6, 6, e.create_material(M(shading=ae.Shading.UNLIT, color=T, texture=solid((0, 0, 200, 255))))))
    red = e.create_mesh(kit.sprite(2, 2, e.create_material(M(shading=ae.Shading.UNLIT, color=T, texture=solid((200, 0, 0, 255)),
                                                              alpha_mode=ae.AlphaMode.ADD, opacity=0.5)), pivot=(0.5, 0.5)))
    green = e.create_mesh(kit.sprite(2, 2, e.create_material(M(shading=ae.Shading.UNLIT, color=T, texture=solid((0, 200, 0, 128)),
                                                                alpha_mode=ae.AlphaMode.ADD)), pivot=(0.5, 0.5)))
    px = shot((back, at(0, 0, 4), {}), (red, at(0, 0, 2), {"billboard": "full"}))
    check(near(px(320, 180), (100, 0, 200)), f"ADD: colour x opacity added to what's behind ({px(320, 180)})")
    a = shot((back, at(0, 0, 4), {}), (red, at(0, 0, 2), {"billboard": "full"}), (green, at(0, 0, 3), {"billboard": "full"}))(320, 180)
    b = shot((back, at(0, 0, 4), {}), (green, at(0, 0, 3), {"billboard": "full"}), (red, at(0, 0, 2), {"billboard": "full"}))(320, 180)
    check(a == b and near(a, (100, 100, 200)), f"ADD: any order, the texture's alpha counts ({a} {b})")
    px = shot((back, at(0, 0, 4), {}), (red, at(0, 0, 5), {"billboard": "full"}))
    check(near(px(320, 180), (0, 0, 200)), f"ADD: behind something opaque, not drawn ({px(320, 180)})")
    e.frame.fog_color = 0xFFFFFF
    px = shot((back, at(0, 0, 4), {}), (red, at(0, 0, 2), {"billboard": "full", "fade": 1.0}))
    e.frame.fog_color = 0x000000
    check(near(px(320, 180), (0, 0, 200)), f"ADD: fade 1 adds nothing (towards black, not the fog colour) ({px(320, 180)})")
    px = shot((back, at(0, 0, 4), {}), (red, at(0, 0, 2), {}))  # its back to the camera: ADD draws both sides
    check(near(px(320, 180), (100, 0, 200)), f"ADD: both sides ({px(320, 180)})")
    two = ((red, at(0.6, 0, 3, 0.4), {"billboard": "full"}), (red, at(-0.6, 0, 3, 0.4), {"billboard": "full"}))
    px = shot((back, at(0, 0, 4), {}), *two)
    d2 = e.stats["draws"]
    shot((back, at(0, 0, 4), {}), two[0])
    check(near(px(250, 180), (100, 0, 200)) and near(px(390, 180), (100, 0, 200)) and e.stats["draws"] == d2,
          f"ADD: instanced, one draw for both ({px(250, 180)} {px(390, 180)}, {d2} draws)")

    # kit.glow_texture: bright in the middle, nothing at the edge
    dot = e.create_mesh(kit.sprite(2, 2, e.create_material(M(shading=ae.Shading.UNLIT, color=T, texture=kit.glow_texture(e),
                                                              alpha_mode=ae.AlphaMode.ADD)), pivot=(0.5, 0.5)))
    px = shot((dot, at(0, 0, 2), {"billboard": "full"}))
    mid, edge, corner = px(320, 180), px(320 + 150, 180), px(320 + 160, 180 - 160)
    check(mid[0] > 200 and mid[0] > edge[0] and corner == BLACK, f"kit.glow_texture: a soft dot ({mid} {edge} {corner})")

    # in packs: alpha_mode "add"
    pw = PackWriter()
    pw.add_material("glow", shading="unlit", palette_index=9, alpha_mode="add", opacity=0.5)
    pw.add_mesh("dot", [-1, -1, 0, 1, -1, 0, 1, 1, 0, -1, 1, 0], [0, 1, 2, 0, 2, 3], tri_palette=[1, 1],
                submeshes=[(0, 2, "glow")])
    assets = e.load_assets(pw.bytes())
    check(e.material(assets.materials["glow"]).alpha_mode == ae.AlphaMode.ADD, "a pack's material: alpha_mode 'add'")

    # depth_offset: a sprite inside a box (its plane behind the box's front face) shows in front of it with an offset
    # bigger than that, and stays exactly where it was on the screen, also off the middle of the view
    look((0.0, 0.0, 0.0), 0.0)
    unlit = lambda **kw: e.create_material(M(shading=ae.Shading.UNLIT, **kw))  # noqa: E731
    box = e.create_mesh(kit.box(1, 1, 1, kit.pal.RED, material=unlit()))
    plain = e.create_mesh(kit.sprite(0.6, 0.6, unlit(palette_index=kit.pal.GREEN), pivot=(0.5, 0.5)))
    lifted = e.create_mesh(kit.sprite(0.6, 0.6, unlit(palette_index=kit.pal.GREEN, depth_offset=0.5), pivot=(0.5, 0.5)))
    full = {"billboard": "full"}
    x = 320 - int(1.5 / 4 * 320 / math.tan(math.radians(37.5)))  # the box's middle on the screen (+x is left, yaw 0)
    inside = lambda sprite: shot((box, at(1.5, 0, 4), {}), (sprite, at(1.5, 0, 3.8), full))  # noqa: E731
    hidden, shown = inside(plain)(x, 180), inside(lifted)(x, 180)
    check(near(hidden, PAL_RED), f"a sprite inside a box: hidden by its front face ({hidden})")
    check(near(shown, PAL_GREEN), f"depth_offset 0.5: the sprite in front of the box ({shown})")
    a_, b_ = shot((plain, at(1.5, 0.5, 3.8), full)), shot((lifted, at(1.5, 0.5, 3.8), full))
    row = [(x + dx, 180 - 50) for dx in range(-60, 61, 2)] + [(x, 180 - 50 + dy) for dy in range(-60, 61, 2)]
    check(all(a_(*q) == b_(*q) for q in row), "depth_offset: the same pixels on the screen, off the middle too")
    check(e.material(unlit(depth_offset=0.5)).depth_offset == 0.5, "depth_offset read back")
    pw = PackWriter()
    pw.add_material("lifted", palette_index=3, depth_offset=0.45)
    pw.add_material("plain", palette_index=3)
    got = e.load_assets(pw.bytes()).materials
    check(abs(e.material(got["lifted"]).depth_offset - 0.45) < 1e-6 and e.material(got["plain"]).depth_offset == 0,
          "a pack's material: depth_offset")
    try:
        e.create_material(M(depth_offset=-1))
        check(False, "a negative depth_offset refused")
    except ValueError:
        check(True, "a negative depth_offset refused")
    e.close()

if failures:
    print(f"{failures} failed")
sys.exit(1 if failures else 0)
