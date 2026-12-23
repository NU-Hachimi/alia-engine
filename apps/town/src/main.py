"""Town: a stress scene for the handheld (docs/architecture.md §6.2). A generated town drawn through the same path as a
game (Python, World, culling, instancing, rigs, billboards, particles), to see what the board holds at 60 Hz:

- houses in six variants, with windows, doors, chimneys and roofs (about 400 triangles each), and a church with a
  tower in the square;
- trees in three kinds, bushes and garden fences;
- grass and flowers as upright billboards from one small atlas;
- street lamps with soft ADD glows, chimney smoke, a fountain;
- NPCs walking the streets: rigs of nine bones with a walk animation, steered in Python.

    alia run -- --detail 2        twice the trees, bushes, grass, flowers and NPCs in each block; START cycles
                                  0.5 / 1 / 2 / 4 (the houses stay four a block)
    alia run -- --blocks 9        a bigger town (odd; default 7 x 7: more than the fog lets you see)
    alia run -- --tour            the camera flies a fixed loop over the town (for measuring)
    alia run -- --report          print a summary when it ends
    alia run -- --bench           the benchmark: headless, each detail in turn on the tour, N frames between two
                                  waits for the GPU (as alia-bench does), a line per detail; --render 854x480 etc.

The left stick moves, the right stick looks, L1 / R1 go down / up; SOUTH hides the stats.
"""

import argparse
import math
import os
import random
import sys
import time
from array import array

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "python"))  # the cart's content/python: the engine, the kit

import alia_engine as ae  # noqa: E402
import alia_kit as kit  # noqa: E402
from alia_pack import PackWriter  # noqa: E402

P = kit.pal
BLOCK, STREET = 20.0, 5.0             # a block of houses and gardens, the street round it
PITCH = BLOCK + STREET
WALK_SPEED = 1.4


class Geo:
    """Triangles in palette colours, built up from parts and made into one mesh: a house is one mesh (one draw per
    distinct mesh in view, however many parts it has)."""

    def __init__(self):
        self.p, self.i, self.c = [], [], []

    def tri_mesh(self, positions, indices, colours):
        base = len(self.p) // 3
        self.p += positions
        self.i += [base + k for k in indices]
        self.c += colours
        return self

    def box(self, sx, sy, sz, colour, centre=(0.0, 0.0, 0.0)):
        p = [-1, -1, -1, 1, -1, -1, 1, 1, -1, -1, 1, -1, -1, -1, 1, 1, -1, 1, 1, 1, 1, -1, 1, 1]
        i = [0, 3, 2, 0, 2, 1, 4, 5, 6, 4, 6, 7, 0, 1, 5, 0, 5, 4, 2, 3, 7, 2, 7, 6, 1, 2, 6, 1, 6, 5, 0, 4, 7, 0, 7, 3]
        half = (sx / 2, sy / 2, sz / 2)
        faces = [colour] * 6 if isinstance(colour, int) else list(colour)
        return self.tri_mesh([v * half[k % 3] + centre[k % 3] for k, v in enumerate(p)], i,
                             [f for f in faces for _ in (0, 1)])

    def roof(self, w, d, h, colour, gable, y0, overhang=0.35):
        """A gable roof over a w x d footprint from height y0, its ridge along x; gable: the end walls' colour."""
        x, z = w / 2 + overhang, d / 2 + overhang
        p = [-x, y0, -z, x, y0, -z, x, y0 + h, 0, -x, y0 + h, 0, -x, y0, z, x, y0, z,   # slopes
             -w / 2, y0, -d / 2, -w / 2, y0, d / 2, -w / 2, y0 + h, 0, w / 2, y0, -d / 2, w / 2, y0, d / 2, w / 2, y0 + h, 0]
        i = [0, 3, 2, 0, 2, 1, 4, 5, 2, 4, 2, 3, 0, 1, 5, 0, 5, 4, 6, 7, 8, 9, 11, 10]
        return self.tri_mesh(p, i, [colour] * 6 + [gable] * 2)

    def cone(self, r, h, colour, y0=0.0, segments=10):
        p, i = [0.0, y0 + h, 0.0, 0.0, y0, 0.0], []
        for s in range(segments):
            u = 2 * math.pi * s / segments
            p += [r * math.cos(u), y0, r * math.sin(u)]
        for s in range(segments):
            a, b = 2 + s, 2 + (s + 1) % segments
            i += [0, b, a, 1, a, b]
        return self.tri_mesh(p, i, [colour] * (2 * segments))

    def cylinder(self, r, h, colour, y0=0.0, segments=8):
        p, i = [], []
        for s in range(segments):
            u = 2 * math.pi * s / segments
            p += [r * math.cos(u), y0, r * math.sin(u), r * math.cos(u), y0 + h, r * math.sin(u)]
        for s in range(segments):
            a, b = 2 * s, 2 * ((s + 1) % segments)
            i += [a, b + 1, b, a, a + 1, b + 1]
        return self.tri_mesh(p, i, [colour] * (2 * segments))

    def ball(self, r, colour, centre, rings=5, segments=8):
        p, i = [], []
        for ring in range(rings + 1):
            v = math.pi * ring / rings
            for s in range(segments + 1):
                u = 2 * math.pi * s / segments
                p += [centre[0] + r * math.sin(v) * math.cos(u), centre[1] + r * math.cos(v),
                      centre[2] + r * math.sin(v) * math.sin(u)]
        for ring in range(rings):
            for s in range(segments):
                a = ring * (segments + 1) + s
                b, c = a + 1, a + segments + 1
                if ring > 0:
                    i += [a, b, c]
                if ring < rings - 1:
                    i += [b, c + 1, c]
        return self.tri_mesh(p, i, [colour] * (len(i) // 3))

    def mesh(self, e):
        return e.create_mesh(ae.Mesh(array("f", self.p).tobytes(), array("H", self.i).tobytes(), tri_palette=bytes(self.c)))

    @property
    def triangles(self):
        return len(self.i) // 3


def house(rng):
    """A house facing -Z (its door): walls, a base, corner posts, windows with frames and sills on every side, a
    gable roof and a chimney; one or two storeys."""
    g = Geo()
    w, d = rng.uniform(5.0, 7.0), rng.uniform(4.5, 6.0)
    storeys = rng.choice((1, 2, 2))
    h = 2.8 * storeys
    wall, trim = rng.choice((P.CREAM, P.TAN, P.LIGHT_GREY, P.PINK, P.NEAR_WHITE)), rng.choice((P.BROWN, P.CHARCOAL, P.SLATE))
    roof = rng.choice((P.RED, P.BROWN, P.SLATE, P.NAVY, P.CORAL))
    g.box(w + 0.3, 0.4, d + 0.3, P.STONE, (0, 0.2, 0))
    g.box(w, h, d, wall, (0, 0.4 + h / 2, 0))
    for sx in (-1, 1):
        for sz in (-1, 1):
            g.box(0.25, h, 0.25, trim, (sx * w / 2, 0.4 + h / 2, sz * d / 2))
    g.box(1.1, 2.1, 0.12, P.BROWN, (0, 0.4 + 1.05, -d / 2 - 0.05))           # the door
    g.box(1.4, 0.15, 0.6, P.STONE, (0, 0.47, -d / 2 - 0.35))                 # its step

    def window(cx, cy, cz, facing_x):
        size = (0.12, 1.0, 0.9) if facing_x else (0.9, 1.0, 0.12)
        frame = (0.14, 1.2, 1.1) if facing_x else (1.1, 1.2, 0.14)
        out = 0.03 if cx > 0 or cz > 0 else -0.03
        g.box(*frame, trim, (cx + (out if facing_x else 0), cy, cz + (0 if facing_x else out)))
        g.box(*size, P.SKY, (cx + (2 * out if facing_x else 0), cy, cz + (0 if facing_x else 2 * out)))
        g.box(*((0.3, 0.1, 1.2) if facing_x else (1.2, 0.1, 0.3)), P.STONE,
              (cx + (3 * out if facing_x else 0), cy - 0.6, cz + (0 if facing_x else 3 * out)))

    for s in range(storeys):
        y = 0.4 + 2.8 * s + 1.6
        for x in (-w / 3, w / 3):
            if s or abs(x) > 0.9:
                window(x, y, -d / 2, False)
            window(x, y, d / 2, False)
        window(-w / 2, y, 0, True)
        window(w / 2, y, 0, True)
    g.roof(w, d, rng.uniform(1.6, 2.4), roof, wall, 0.4 + h)
    cx = rng.choice((-1, 1)) * w * 0.28
    g.box(0.6, 1.8, 0.6, P.STONE, (cx, 0.4 + h + 1.2, d * 0.18))
    g.box(0.75, 0.15, 0.75, P.CHARCOAL, (cx, 0.4 + h + 2.1, d * 0.18))
    return g, (cx, 0.4 + h + 2.2, d * 0.18), (w, d)


def church():
    g = Geo()
    g.box(9.5, 0.5, 15.5, P.STONE, (0, 0.25, 0))
    g.box(9.0, 7.0, 15.0, P.LIGHT_GREY, (0, 4.0, 0))
    first = len(g.p) // 3
    g.roof(15.0, 9.0, 4.0, P.SLATE, P.LIGHT_GREY, 7.5)       # made with its ridge along x, then turned to run along z
    turn_roof(g, first, len(g.p) // 3)
    for k in range(5):                                         # tall windows down both sides
        z = -5.6 + 2.8 * k
        for sx in (-1, 1):
            g.box(0.15, 3.2, 1.0, P.CHARCOAL, (sx * 4.55, 4.2, z))
            g.box(0.1, 2.8, 0.7, P.VIOLET, (sx * 4.6, 4.2, z))
    g.box(4.0, 14.0, 4.0, P.LIGHT_GREY, (0, 7.0, -9.0))       # the tower in front
    for y in (6.0, 10.0):
        for sx, sz in ((0, -2.05), (2.05, 0), (-2.05, 0)):
            g.box(0.9 if sz else 0.12, 1.6, 0.12 if sz else 0.9, P.CHARCOAL, (sx, y, -9.0 + sz))
    g.box(4.6, 0.5, 4.6, P.STONE, (0, 14.2, -9.0))
    cone = Geo().cone(2.6, 7.0, P.SLATE, 14.4, 12)
    for k in range(0, len(cone.p), 3):
        cone.p[k + 2] -= 9.0
    g.tri_mesh(cone.p, cone.i, cone.c)
    g.box(1.8, 3.0, 0.3, P.BROWN, (0, 1.9, -11.05))
    return g


def turn_roof(g, first_vertex, last_vertex):
    for v in range(first_vertex, last_vertex):
        x, z = g.p[3 * v], g.p[3 * v + 2]
        g.p[3 * v], g.p[3 * v + 2] = z, -x


def tree(kind):
    g = Geo()
    if kind == 0:     # a fir: three cones
        g.cylinder(0.25, 1.4, P.BROWN)
        for k, (r, y) in enumerate(((1.8, 1.0), (1.4, 2.4), (1.0, 3.7))):
            g.cone(r, 2.0, P.FOREST if k % 2 else P.GREEN, y, 12)
    elif kind == 1:   # a round tree: a trunk and three clumps
        g.cylinder(0.3, 2.4, P.BROWN)
        for cx, cy, cz, r in ((0, 3.6, 0, 1.8), (0.9, 3.0, 0.5, 1.2), (-0.8, 3.2, -0.6, 1.3)):
            g.ball(r, P.GRASS if cx else P.GREEN, (cx, cy, cz), 6, 10)
    else:             # a slim poplar
        g.cylinder(0.2, 1.6, P.BROWN)
        g.ball(1.0, P.LIME, (0, 3.8, 0), 7, 8)
        for k in range(0, len(g.p), 3):
            if g.p[k + 1] > 1.7:
                g.p[k + 1] = 3.8 + (g.p[k + 1] - 3.8) * 2.4
    return g


def lamp():
    g = Geo()
    g.cylinder(0.09, 3.6, P.CHARCOAL)
    g.box(0.8, 0.08, 0.08, P.CHARCOAL, (0.35, 3.5, 0))
    g.box(0.36, 0.45, 0.36, P.GLOW_YELLOW, (0.7, 3.2, 0))
    g.box(0.46, 0.08, 0.46, P.CHARCOAL, (0.7, 3.45, 0))
    return g


def walker(colours):
    shirt, trousers, skin = colours
    return {"hips": Geo().box(0.42, 0.18, 0.25, trousers), "torso": Geo().box(0.5, 0.55, 0.3, shirt, (0, 0.275, 0)),
            "head": Geo().box(0.3, 0.3, 0.3, skin, (0, 0.15, 0)), "leg": Geo().box(0.16, 0.75, 0.16, trousers, (0, -0.375, 0)),
            "arm": Geo().box(0.12, 0.27, 0.12, shirt, (0, -0.135, 0))}


def walker_rig():
    legs = {"leg_l": [[30, 0, 0], [0, 0, 0], [-30, 0, 0], [0, 0, 0]], "leg_r": [[-30, 0, 0], [0, 0, 0], [30, 0, 0], [0, 0, 0]]}
    arms = {"arm_l": [[-25, 0, 0], [0, 0, 0], [25, 0, 0], [0, 0, 0]], "arm_r": [[25, 0, 0], [0, 0, 0], [-25, 0, 0], [0, 0, 0]],
            "forearm_l": [[-20, 0, 0], [-10, 0, 0], [-20, 0, 0], [-10, 0, 0]],
            "forearm_r": [[-20, 0, 0], [-10, 0, 0], [-20, 0, 0], [-10, 0, 0]]}
    return {
        "bones": [{"name": "hips", "parent": None, "offset": [0, 0.75, 0], "mesh": "hips"},
                  {"name": "torso", "parent": "hips", "offset": [0, 0.09, 0], "mesh": "torso"},
                  {"name": "head", "parent": "torso", "offset": [0, 0.56, 0], "mesh": "head"},
                  {"name": "leg_l", "parent": "hips", "offset": [0.12, 0, 0], "mesh": "leg"},
                  {"name": "leg_r", "parent": "hips", "offset": [-0.12, 0, 0], "mesh": "leg"},
                  {"name": "arm_l", "parent": "torso", "offset": [0.32, 0.52, 0], "mesh": "arm"},
                  {"name": "arm_r", "parent": "torso", "offset": [-0.32, 0.52, 0], "mesh": "arm"},
                  {"name": "forearm_l", "parent": "arm_l", "offset": [0, -0.27, 0], "mesh": "arm"},
                  {"name": "forearm_r", "parent": "arm_r", "offset": [0, -0.27, 0], "mesh": "arm"}],
        "anims": [{"name": "walk", "loop": True, "keys": 4, "tracks": {**legs, **arms}, "root_y": [0.0, 0.04, 0.0, 0.04]}],
    }


def foliage_atlas(e):
    """A 64 x 16 atlas of four 16 x 16 cards: grass, and flowers in three colours (CUTOUT: clear texels drop)."""
    W = 64
    px = bytearray(W * 16 * 4)
    rng = random.Random(7)
    def put(x, y, rgb):
        if 0 <= x < W and 0 <= y < 16:
            px[(y * W + x) * 4:(y * W + x) * 4 + 4] = bytes((*rgb, 255))
    for card, head in enumerate((None, (230, 80, 90), (250, 220, 80), (150, 120, 230))):
        x0 = card * 16
        for blade in range(7 if head is None else 3):
            bx, top = x0 + 2 + rng.randrange(12), rng.randrange(1, 7) if head is None else rng.randrange(4, 8)
            for y in range(top, 16):
                lean = (16 - y) * (blade % 3 - 1) // 6
                put(bx + lean, y, (60 + rng.randrange(40), 150 + rng.randrange(60), 50))
            if head is not None:
                for dx, dy in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
                    put(bx + (16 - top) * (blade % 3 - 1) // 6 + dx, top - 1 + dy, head if (dx or dy) else (255, 240, 120))
    tex = e.create_texture(W, 16, bytes(px))
    return tex, [(k * 16 / W, 0.0, (k + 1) * 16 / W, 1.0) for k in range(4)]


WARM = 90  # bench: frames to settle after a rebuild


class Town:
    def __init__(self, detail=1.0, blocks=7, tour=False, report=False, bench=None, bench_frames=300):
        self.detail, self.blocks, self.tour, self.report = detail, blocks | 1, tour or bool(bench), report
        self.bench, self.bench_frames, self.bench_rows, self.frame = bench, bench_frames, [], 0
        if bench:
            self.detail = bench[0]

    # ---- building the town --------------------------------------------------------------------------------------
    def init(self, e):
        self.e, self.t, self.show_stats = e, 0.0, True
        kit.environment(e, "day")
        e.frame.fog_near, e.frame.fog_full = 45.0, 88.0
        self.meshes = {}
        self.rng = random.Random(1)
        rng = self.rng
        houses = [house(rng) for _ in range(6)]
        self.meshes["house"] = [(g.mesh(e), chimney, size, g.triangles) for g, chimney, size in houses]
        ch = church()
        self.meshes["church"] = ch.mesh(e)
        self.meshes["trees"] = [tree(k).mesh(e) for k in range(3)]
        self.meshes["bush"] = Geo().ball(0.8, P.FOREST, (0, 0.45, 0), 4, 7).mesh(e)
        self.meshes["fence"] = (Geo().box(0.1, 1.0, 0.1, P.BROWN, (-1.2, 0.5, 0)).box(0.1, 1.0, 0.1, P.BROWN, (1.2, 0.5, 0))
                                .box(2.5, 0.08, 0.06, P.TAN, (0, 0.75, 0)).box(2.5, 0.08, 0.06, P.TAN, (0, 0.4, 0)).mesh(e))
        self.meshes["lamp"] = lamp().mesh(e)
        self.tris = {"house": [t for *_, t in self.meshes["house"]], "church": ch.triangles,
                     "trees": [tree(k).triangles for k in range(3)], "lamp": lamp().triangles}
        M = ae.Material
        tex, cards = foliage_atlas(e)
        cut = dict(shading=ae.Shading.UNLIT, color=ae.ColorSource.TEXTURE, texture=tex, alpha_mode=ae.AlphaMode.CUTOUT)
        self.meshes["cards"] = [e.create_mesh(kit.sprite(0.9, 0.9, e.create_material(M(**cut, uv_rect=r)))) for r in cards]
        glow = e.create_material(M(shading=ae.Shading.UNLIT, color=ae.ColorSource.TEXTURE, texture=kit.glow_texture(e),
                                   alpha_mode=ae.AlphaMode.ADD, palette_index=P.GLOW_YELLOW, opacity=0.8))
        self.meshes["glow"] = e.create_mesh(kit.sprite(1.4, 1.4, glow, pivot=(0.5, 0.5)))
        smoke_mat = e.create_material(M(shading=ae.Shading.UNLIT, color=ae.ColorSource.TEXTURE, texture=kit.glow_texture(e),
                                        alpha_mode=ae.AlphaMode.BLEND, palette_index=P.LIGHT_GREY, opacity=0.5))
        self.smoke = e.particles(e.create_mesh(kit.sprite(1.0, 1.0, smoke_mat, pivot=(0.5, 0.5))), lifetime=(2.5, 3.5),
                                 speed=(0.2, 0.4), velocity=(0.3, 0.8, 0.0), size=(0.5, 0.8), shape="sphere", radius=0.15,
                                 size_over_life=[(0.0, 0.4), (1.0, 1.6)], fade_over_life=[(0.0, 0.0), (0.2, 1.0), (1.0, 0.0)],
                                 billboard="full", max_particles=24)
        drop = e.create_mesh(kit.sprite(1.0, 1.0, e.create_material(M(shading=ae.Shading.UNLIT, color=ae.ColorSource.TEXTURE,
                             texture=kit.glow_texture(e), alpha_mode=ae.AlphaMode.ADD, palette_index=P.GLOW_CYAN)), pivot=(0.5, 0.5)))
        self.fountain = e.particles(drop, lifetime=(1.2, 1.6), speed=(3.5, 4.5), angle=0.25, shape="cone", size=(0.12, 0.18),
                                    gravity=1.0, billboard="full", max_particles=160)
        npc_sets = [{n: g.mesh(e) for n, g in walker(c).items()}
                    for c in ((P.RED, P.NAVY, P.TAN), (P.TEAL, P.BROWN, P.CREAM), (P.ORANGE, P.SLATE, P.TAN),
                              (P.VIOLET, P.CHARCOAL, P.CREAM), (P.YELLOW, P.BLUE, P.TAN))]
        self.npc_meshes = npc_sets
        pack = PackWriter()
        pack.add_rig("walker", walker_rig())
        self.rig = e.load_rigs(pack.bytes())["walker"]
        self.ground = e.create_mesh(kit.plane(400.0, 400.0, P.GRASS, 1))
        self.street = e.create_mesh(kit.box(1.0, 0.04, 1.0, P.STONE))
        self.w = e.world
        self.cam = None
        self.build(self.detail)

        span = self.n * PITCH
        self.attach_camera((0.0, 9.0, -span / 2 - 6.0), 0.0, -0.3)
        self.samples, self.started = [], None

    def attach_camera(self, position, yaw, pitch):
        cam = self.w.camera
        cam.far, cam.fov_x = 90.0, math.radians(75)
        cam.position, cam.yaw, cam.pitch = position, yaw, pitch
        self.cam = cam
        self.fly = kit.FlyCamera(cam, speed=10.0, look_speed=1.6, min_pitch=-1.3, max_pitch=1.3, level=True)

    def build(self, detail):
        """The town: blocks x blocks of four houses each (the square in the middle), and per block, times `detail`,
        3 trees, 4 bushes, 30 grass and flower cards and 0.75 NPC."""
        w, rng = self.w, random.Random(2)
        keep = None
        if getattr(self, "cam", None) is not None:   # clear() takes the camera too: keep where it was
            keep = (self.cam.position, self.cam.yaw, self.cam.pitch)
        w.clear()
        if keep is not None:
            self.attach_camera(*keep)
        self.detail = detail
        n = self.n = self.blocks  # odd: the square (the church) is in the middle block
        w.spawn(self.ground)
        span = n * PITCH
        off = -span / 2
        for k in range(n + 1):    # streets, both ways
            c = off + k * PITCH - STREET / 2
            w.spawn(self.street, position=(c, 0.0, 0.0), scale=(STREET, 1.0, span + STREET))
            w.spawn(self.street, position=(0.0, 0.0, c), scale=(span + STREET, 1.0, STREET))
            for j in range(n + 1):  # a lamp at every crossing
                if (k + j) % 2 == 0:
                    lamp_node = w.spawn(self.meshes["lamp"], position=(c + 2.2, 0.0, off + j * PITCH - STREET / 2 + 2.2),
                                        yaw=rng.uniform(0, 6.3))
                    w.spawn(self.meshes["glow"], parent=lamp_node, position=(0.7, 3.2, 0.0), billboard="full")
        self.houses = 0
        for bx in range(n):
            for bz in range(n):
                cx, cz = off + bx * PITCH + BLOCK / 2, off + bz * PITCH + BLOCK / 2
                if bx == n // 2 and bz == n // 2:
                    church_node = w.spawn(self.meshes["church"], position=(cx, 0.0, cz + 2.0))
                    w.spawn(self.street, position=(cx, 0.0, cz), scale=(BLOCK, 1.0, BLOCK))
                    w.spawn_emitter(self.fountain, position=(cx, 0.3, cz - 7.0), rate=90, seed=5)
                    continue
                self.block(cx, cz, rng)
        self.npcs = []
        for k in range(round(0.75 * detail * n * n)):
            x, z = self.crossing(rng.randrange(n + 1), rng.randrange(n + 1))
            node = w.spawn_rig(self.rig, position=(x, 0.0, z), meshes=self.npc_meshes[k % len(self.npc_meshes)])
            node.animator.play("walk", speed=170.0)
            node.animator.phase = rng.uniform(0, 256)
            self.npcs.append([node, (x, z), self.next_target((x, z), rng), rng.uniform(0.85, 1.15)])

    def block(self, cx, cz, rng):
        w = self.w
        for sx, sz in ((-1, -1), (1, -1), (-1, 1), (1, 1)):         # a house at each corner, its door to the street
            mesh, chimney, (hw, hd), _ = self.meshes["house"][rng.randrange(6)]
            yaw = 0.0 if sz < 0 else math.pi
            node = w.spawn(mesh, position=(cx + sx * 5.0, 0.0, cz + sz * 5.3), yaw=yaw)
            self.houses += 1
            if rng.random() < 0.3:
                w.spawn_emitter(self.smoke, parent=node, position=chimney, rate=3, seed=rng.randrange(1000))
        k = self.detail
        for _ in range(round(3 * k)):
            w.spawn(self.meshes["trees"][rng.randrange(3)], position=(cx + rng.uniform(-8, 8), 0.0, cz + rng.uniform(-1.5, 1.5)),
                    yaw=rng.uniform(0, 6.3), scale=rng.uniform(0.8, 1.2))
        for _ in range(round(4 * k)):
            w.spawn(self.meshes["bush"], position=(cx + rng.uniform(-9, 9), 0.0, cz + rng.uniform(-9, 9)), scale=rng.uniform(0.7, 1.3))
        for f in range(8):                                           # garden fences along the middle
            w.spawn(self.meshes["fence"], position=(cx - 8.75 + 2.5 * f, 0.0, cz + (2.6 if f % 2 else -2.6)))
        for _ in range(round(30 * k)):                                # grass and flowers
            card = 0 if rng.random() < 0.7 else 1 + rng.randrange(3)
            w.spawn(self.meshes["cards"][card], position=(cx + rng.uniform(-9.5, 9.5), 0.0, cz + rng.uniform(-9.5, 9.5)),
                    billboard="upright", scale=rng.uniform(0.7, 1.2))

    def crossing(self, i, j):
        off = -self.n * PITCH / 2 - STREET / 2
        return off + i * PITCH, off + j * PITCH

    def next_target(self, at, rng):
        off = -self.n * PITCH / 2 - STREET / 2
        i, j = round((at[0] - off) / PITCH), round((at[1] - off) / PITCH)
        options = [(i + di, j + dj) for di, dj in ((1, 0), (-1, 0), (0, 1), (0, -1)) if 0 <= i + di <= self.n and 0 <= j + dj <= self.n]
        return self.crossing(*rng.choice(options))

    # ---- the loop --------------------------------------------------------------------------------------------------
    def fixed_update(self, e, dt):
        t0 = time.perf_counter()
        self.t += dt
        i, pressed = e.input, e.input.pressed
        if pressed & ae.START:
            levels = (0.5, 1.0, 2.0, 4.0)
            self.build(levels[(levels.index(self.detail) + 1) % len(levels)] if self.detail in levels else 1.0)
        if pressed & ae.SOUTH:
            self.show_stats = not self.show_stats
        if self.tour:
            r, a = self.n * PITCH * 0.3, self.t * 0.12             # round the square, above the roofs, looking in
            self.cam.position = (r * math.sin(a), 15.0, -r * math.cos(a))
            self.cam.yaw, self.cam.pitch = -a + 0.35, -0.45
        else:
            dead = lambda v: 0.0 if abs(v) < 0.15 else v  # noqa: E731
            up = (1 if i.held & ae.R1 else 0) - (1 if i.held & ae.L1 else 0)
            self.fly.update((dead(i.lx), dead(i.ly)), (dead(i.rx), dead(i.ry)), up, dt, floor=1.0)
        rng = self.rng
        for npc in self.npcs:                                        # walk to the next crossing, then pick another
            node, at, target, speed = npc
            dx, dz = target[0] - at[0], target[1] - at[1]
            d = math.hypot(dx, dz)
            step = WALK_SPEED * speed * dt
            if d <= step:
                npc[1], npc[2] = target, self.next_target(target, rng)
                continue
            at = (at[0] + dx / d * step, at[1] + dz / d * step)
            npc[1] = at
            node.position = (at[0], 0.0, at[1])
            node.yaw = math.atan2(dx, dz)
        self.update_ms = (time.perf_counter() - t0) * 1000.0

    def bench_tick(self, e):
        """Bench: each detail for WARM frames, then bench_frames frames between two waits for the GPU (e.finish),
        in the runtime's own loop (ae.run --headless: a step a frame, as fast as it goes)."""
        span = WARM + self.bench_frames + 1
        k, local = divmod(self.frame, span)
        self.frame += 1
        if k >= len(self.bench):
            return
        if local == 0 and k > 0:
            self.build(self.bench[k])
        elif local == WARM:
            e.finish()
            self.samples, self.started, self.t0 = [], (time.perf_counter(), 0), time.perf_counter()
        elif local == span - 1:
            e.finish()
            ms = (time.perf_counter() - self.t0) * 1000.0 / self.bench_frames
            avg = lambda i: sum(x[i] for x in self.samples) / max(1, len(self.samples))  # noqa: E731
            row = (self.detail, self.n, self.w.count, len(self.npcs), ms, avg(0), avg(1), avg(2), avg(4), avg(5))
            self.bench_rows.append(row)
            print("%7g %4dx%-1d %6d %5d %9.2f %6.1f %6.0f %7.0f %6.0f %7.2f %6.2f"
                  % (row[0], row[1], row[1], row[2], row[3], ms, 1000 / ms, *row[5:]), flush=True)

    def render(self, e, alpha):
        if self.bench:
            if self.frame == 0:
                print(f"{'detail':>7} {'blocks':>6} {'nodes':>6} {'npcs':>5} {'ms/frame':>9} {'fps':>6} {'draws':>6} "
                      f"{'tris':>7} {'inst':>6} {'cpu ms':>7} {'py ms':>6}", flush=True)
            self.bench_tick(e)
        s = e.stats
        now = time.perf_counter()
        if self.started is None and self.t > 1.0 and not self.bench:   # skip the first second (building, warm-up)
            self.started = (now, len(self.samples))
        if self.started is not None:
            self.samples.append((s["draws"], s["triangles"], s["instances"], s["culled"], s["cpu_ms"],
                                 getattr(self, "update_ms", 0.0)))
        if not self.show_stats:
            return
        lines = [f"TOWN  DETAIL x{self.detail:g}  {self.n}x{self.n} BLOCKS  {self.houses} HOUSES  {len(self.npcs)} NPCS",
                 f"DRAWS {s['draws']}  TRIS {s['triangles']}  INST {s['instances']}  CULLED {s['culled']}",
                 f"CPU {s['cpu_ms']:.1f} MS  PY {getattr(self, 'update_ms', 0.0):.1f} MS  START: DETAIL"]
        for k, text in enumerate(lines):
            kit.say(e, 6, 6 + 10 * k, text)

    def shutdown(self, e):
        if not self.report or self.started is None:
            return
        frames = len(self.samples) - self.started[1]
        seconds = time.perf_counter() - self.started[0]
        avg = lambda k: sum(x[k] for x in self.samples) / max(1, len(self.samples))  # noqa: E731
        peak = lambda k: max((x[k] for x in self.samples), default=0)  # noqa: E731
        print(f"town detail x{self.detail:g}: {self.n}x{self.n} blocks, {self.houses} houses, {len(self.npcs)} npcs, "
              f"{self.w.count} nodes")
        print(f"  meshes: house {min(self.tris['house'])}-{max(self.tris['house'])} tris, church {self.tris['church']}, "
              f"trees {self.tris['trees']}, lamp {self.tris['lamp']}")
        print(f"  per frame: draws {avg(0):.0f} (max {peak(0)}), triangles {avg(1):.0f} (max {peak(1)}), "
              f"instances {avg(2):.0f}, culled {avg(3):.0f}")
        print(f"  cpu: engine {avg(4):.2f} ms (max {peak(4):.2f}), python update {avg(5):.2f} ms (max {peak(5):.2f})")
        print(f"  {frames} frames in {seconds:.2f} s: {frames / max(seconds, 1e-6):.1f} fps")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--detail", type=float, default=1.0)
    parser.add_argument("--blocks", type=int, default=7)
    parser.add_argument("--tour", action="store_true")
    parser.add_argument("--report", action="store_true")
    parser.add_argument("--bench", action="store_true")
    parser.add_argument("--bench-frames", type=int, default=300)
    parser.add_argument("--bench-details", default="0.5,1,2,4,8")
    args = parser.parse_args(ae.strip_runtime_flags(sys.argv[1:]))
    argv = sys.argv[1:]
    bench = [float(v) for v in args.bench_details.split(",")] if args.bench else None
    if bench:  # headless, a fixed number of frames: every detail's warm-up and timed frames
        argv = ["--headless", "--frames", str(len(bench) * (WARM + args.bench_frames + 1) + 1), *argv]
    ae.run(Town(args.detail, args.blocks, args.tour, args.report, bench, args.bench_frames), argv=argv,
           title="alia-engine town", app_id="pad.alia.engine.town")


if __name__ == "__main__":
    main()
