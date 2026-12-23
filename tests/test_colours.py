"""Palette colours as overrides (docs/api.md §2, §3): every index 0..31 is a colour (0 is black) and None means "the
mesh's own colours", for a material's palette_index, an instance's tint (draw, spawn, a node, set_subtree) and a
particle template's tint; in packs a stored 0 is black only with the material's flags bit 3 (docs/formats.md)."""

import os
import sys
import tempfile

import alia_engine as ae
import alia_kit as kit

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "tools"))
from alia_pack import PackError, PackWriter  # noqa: E402
from png_pixels import near, pixel  # noqa: E402

failures = 0


def check(ok, what):
    global failures
    print(("ok   " if ok else "FAIL ") + what)
    failures += not ok


def refused(fn):
    try:
        fn()
        return False
    except (ValueError, TypeError, PackError):
        return True


check(ae.Material().palette_index is None, "Material(): palette_index None (the mesh's colours)")
check(ae.Material(palette_index=0).palette_index == 0, "palette_index 0 is a colour (black)")
m = ae.Material(palette_index=5)
m.palette_index = None
check(m.palette_index is None, "palette_index set back to None")
check(refused(lambda: ae.Material(palette_index=32)) and refused(lambda: ae.Material(palette_index=-1)),
      "palette_index outside 0..31 refused")

with tempfile.TemporaryDirectory() as tmp:
    e = ae.Engine(headless=True, size=(640, 360))
    e.frame.sky_top = e.frame.sky_horizon = 0x808080  # grey: neither black nor white
    e.frame.fog_steps = 0
    e.frame.eye, e.frame.yaw, e.frame.pitch = (0.0, 0.0, 0.0), 0.0, 0.0
    at = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 3]

    def middle(*draws):
        for _ in range(2):
            e.poll()
            for mesh, kw in draws:
                e.draw(mesh, at, **kw)
            e.end_frame()
        path = os.path.join(tmp, "t.png")
        e.screenshot(path, scene_only=True)
        return pixel(path, 320, 180)

    WHITE, BLACK = (255, 255, 255), (0, 0, 0)
    unlit = lambda **kw: e.create_material(ae.Material(shading=ae.Shading.UNLIT, **kw))  # noqa: E731
    own = e.create_mesh(kit.box(1, 1, 1, kit.pal.WHITE, material=unlit()))
    black = e.create_mesh(kit.box(1, 1, 1, kit.pal.WHITE, material=unlit(palette_index=0)))
    check(near(middle((own, {})), WHITE), f"palette_index None: the mesh's white ({middle((own, {}))})")
    check(near(middle((black, {})), BLACK), f"palette_index 0: black over the mesh's white ({middle((black, {}))})")
    check(near(middle((own, {"tint": 0})), BLACK), "draw(tint=0): black")
    check(near(middle((own, {"tint": None})), WHITE), "draw(tint=None): the mesh's colours")
    check(refused(lambda: e.draw(own, at, tint=32)), "tint outside 0..31 refused")

    # the world: a node's tint, spawn's, set_subtree's (not given: left; None: taken off)
    w = e.world
    a = w.spawn(own)
    b = w.spawn(own, parent=a, tint=0)
    check(a.tint is None and b.tint == 0, "spawn: tint None by default, 0 is black")
    a.set_subtree(fade=0.0)
    check(b.tint == 0, "set_subtree without tint leaves the tints")
    a.set_subtree(tint=3)
    check(a.tint == 3 and b.tint == 3, "set_subtree(tint=3)")
    a.set_subtree(tint=None)
    check(a.tint is None and b.tint is None, "set_subtree(tint=None) takes them off")
    b.tint = 0
    check(b.tint == 0 and refused(lambda: setattr(b, "tint", 40)), "node.tint = 0 is black; 40 refused")
    check(refused(lambda: e.particles(own, tint=32)) and refused(lambda: e.particles(own, tint_over_life=[(0, 40)])),
          "particles: tint and tint_over_life outside 0..31 refused")
    e.particles(own, tint=0, tint_over_life=[(0.5, 0)])

    # packs: palette_index 0 is black (flags bit 3), None is stored as 0 without the bit, as every older pack has it
    pw = PackWriter()
    pw.add_material("black", palette_index=0)
    pw.add_material("own")
    pw.add_material("red", palette_index=kit.pal.RED)
    path = os.path.join(tmp, "c.apak")
    pw.write(path)
    got = e.load_assets(path).materials
    check(e.material(got["black"]).palette_index == 0, "pack: palette_index 0 read back as black")
    check(e.material(got["own"]).palette_index is None, "pack: None (a stored 0 without bit 3, as older packs) read back as None")
    check(e.material(got["red"]).palette_index == kit.pal.RED, "pack: other colours as they are")
    check(refused(lambda: PackWriter().add_material("x", palette_index=32)), "writer: palette_index outside 0..31 refused")

print("all ok" if not failures else f"{failures} failed")
sys.exit(1 if failures else 0)
