"""Town: a stress scene for the handheld (docs/architecture.md §6.2). A generated town drawn through the same path as a
game (Python, World, culling, instancing, rigs, billboards, particles), to see what the board holds at 60 Hz:

- houses in six variants, with windows, doors, chimneys and roofs (400-600 triangles each), and a church with a
  tower in the square;
- trees in three kinds, bushes, garden fences, grass and flowers;
- street lamps with soft ADD glows, chimney smoke, a fountain;
- NPCs walking the streets: rigs of nine bones with a walk animation, steered in Python.

Three looks, to see what each costs (--look, EAST cycles them):
- flat:     palette colours, plants as low-poly meshes, grass and flowers as upright billboards (one draw a mesh);
- textured: the same shapes with textures (plaster, brick, roof tiles, wood, glass, stone, cobbles, grass, bark: tiled,
            with mipmaps), each house one part per texture and colour;
- cards:    textured, and the plants as crossed cards (two or three upright quads through each other, CUTOUT and
            double-sided): trees, bushes, grass and flowers. Few triangles, but large see-through areas.
The textures are made in code: no files.

    alia run -- --detail 2        twice the trees, bushes, grass, flowers and NPCs in each block; START cycles
                                  0.5 / 1 / 2 / 4 (the houses stay four a block)
    alia run -- --look flat       (default cards)
    alia run -- --blocks 9        a bigger town (odd; default 7 x 7: more than the fog lets you see)
    alia run -- --tour            the camera flies a fixed loop over the town (for measuring)
    alia run -- --bench           the benchmark: headless, each look and detail in turn on the tour, N frames between
                                  two waits for the GPU (as alia-bench does), a line each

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
LOOKS = ("flat", "textured", "cards")
WARM = 90                             # bench: frames to settle after a rebuild

# metres per repeat of each tiled texture (None: stretched over the face, 0..1)
TILE = {"plaster": 2.0, "brick": 1.6, "roof": 1.4, "wood": 1.2, "stone": 1.2, "cobble": 2.5, "grass": 3.0,
        "bark": 1.0, "glass": None, "door": None}
CARDS = ("leaves", "fir", "bush", "tuft", "flower_red", "flower_yellow", "flower_violet")
# the flat look: the palette colour of a textured part that is white (untinted) when textured
# the palette's GLOW_ colours are lights (the lamps' lanterns): self-lit, no sun shading, in every look
GLOWS = {P.GLOW_YELLOW, P.GLOW_CYAN, P.GLOW_LIME, P.GLOW_PINK}
FLAT_OF = {"door": P.BROWN, "brick": P.CORAL, "glass": P.SKY, "bark": P.BROWN, "grass": P.GRASS, "cobble": P.STONE}


# ---- textures (made here) -------------------------------------------------------------------------------------------

def _hash(x, y, seed):
    h = (x * 374761393 + y * 668265263 + seed * 2147483647) & 0xFFFFFFFF
    h = ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF
    return (h ^ (h >> 16)) / 0xFFFFFFFF


def _image(n, fn):
    return bytes(b for y in range(n) for x in range(n) for b in fn(x, y))


PALETTE = (0, 0, 0, 255, 255, 255, 200, 200, 200, 140, 140, 140, 80, 80, 80, 35, 35, 40, 220, 60, 50, 240, 140, 40,
           245, 210, 70, 120, 200, 70, 50, 140, 70, 60, 190, 190, 70, 150, 230, 50, 70, 170, 150, 80, 200, 230, 90, 170,
           250, 170, 180, 130, 80, 50, 200, 160, 110, 240, 225, 190, 90, 120, 60, 60, 85, 45, 150, 140, 130, 100, 95, 105,
           170, 210, 240, 110, 150, 200, 255, 240, 150, 255, 120, 90, 120, 240, 255, 200, 255, 140, 255, 160, 240,
           250, 250, 250)   # the engine's default palette (kit.pal's colours)


def make_textures(e):
    """{name: (size, rgba, wrap, mipmaps)}: tiled surfaces (64 x 64, repeat, mipmaps) and see-through cards (CUTOUT).
    Style makes the textures, one per colour a texture is used in."""
    N = 64

    def grey(base, spread, seed):
        return lambda x, y: (lambda v: (v, v, v, 255))(int(base + spread * (_hash(x, y, seed) - 0.5)))

    def brick(x, y):
        row = y // 8
        bx = (x + (8 if row % 2 else 0)) % 16
        if y % 8 == 7 or bx == 15:
            return (205, 200, 190, 255)
        k = _hash((x + (8 if row % 2 else 0)) // 16, row, 3)
        n = _hash(x, y, 4) * 20
        return (int(160 + 30 * k + n), int(80 + 15 * k + n / 2), int(60 + 10 * k + n / 2), 255)

    def roof(x, y):
        row, col = y // 8, (x + (4 if (y // 8) % 2 else 0)) // 8
        fy, fx = y % 8, (x + (4 if (y // 8) % 2 else 0)) % 8
        edge = fy >= 6 - abs(fx - 3.5) * 0.4
        v = 150 if edge else int(205 + 25 * _hash(col, row, 5) + 10 * _hash(x, y, 6) - 12)
        return (v, v, v, 255)

    def wood(x, y):
        if x % 16 == 0:
            return (70, 45, 30, 255)
        g = 25 * math.sin(y * 0.35 + 3 * _hash(x // 16, 0, 7)) + 15 * _hash(x, y, 8)
        return (int(165 + g), int(115 + g * 0.7), int(70 + g * 0.4), 255)

    def stone(x, y):
        row = y // 16
        bx = (x + (16 if row % 2 else 0)) % 32
        if y % 16 == 15 or bx == 31:
            return (120, 118, 112, 255)
        v = int(170 + 35 * _hash((x + (16 if row % 2 else 0)) // 32, row, 9) + 14 * _hash(x, y, 10))
        return (v, v - 3, v - 8, 255)

    cells = [(cx * 16 + 16 * _hash(cx, cy, 11), cy * 16 + 16 * _hash(cx, cy, 12)) for cy in range(-1, 5) for cx in range(-1, 5)]

    def cobble(x, y):
        d = sorted((min((x - px) % N, (px - x) % N) ** 2 + min((y - py) % N, (py - y) % N) ** 2, k)
                   for k, (px, py) in enumerate(cells))[:2]
        if math.sqrt(d[1][0]) - math.sqrt(d[0][0]) < 1.6:
            return (95, 90, 85, 255)
        v = int(150 + 40 * _hash(d[0][1], 0, 13) + 10 * _hash(x, y, 14))
        return (v, v - 4, v - 10, 255)

    def grass(x, y):
        n = _hash(x, y, 15)
        blob = _hash(x // 8, y // 8, 16)
        return (int(70 + 30 * n + 20 * blob), int(130 + 40 * n + 25 * blob), int(50 + 20 * n), 255)

    def bark(x, y):
        s = 30 * math.sin(x * 0.9 + 2 * _hash(x // 4, y // 16, 17)) + 20 * _hash(x, y, 18)
        return (int(110 + s), int(75 + s * 0.7), int(50 + s * 0.4), 255)

    def glass(x, y):  # 32 x 32: panes with a cross bar, a highlight
        if x in (0, 31, 15, 16) or y in (0, 31, 15, 16):
            return (60, 45, 35, 255)
        t = y / 32
        hl = 60 if 8 < (x + y) % 32 < 12 else 0
        return (min(255, int(80 + 60 * t + hl)), min(255, int(120 + 60 * t + hl)), min(255, int(170 + 50 * t + hl)), 255)

    def door(x, y):  # 32 x 32: planks, a frame, a knob
        if x < 2 or x > 29 or y < 2:
            return (60, 40, 28, 255)
        if 23 <= x <= 25 and 16 <= y <= 18:
            return (220, 190, 90, 255)
        return wood(x * 2, y * 2)

    tex = {}
    for name, fn, size in (("plaster", grey(228, 26, 1), N), ("brick", brick, N), ("roof", roof, N), ("wood", wood, N),
                           ("stone", stone, N), ("cobble", cobble, N), ("grass", grass, N), ("bark", bark, N),
                           ("glass", glass, 32), ("door", door, 32)):
        tiled = TILE[name] is not None
        tex[name] = (size, _image(size, fn), "repeat" if tiled else "clamp", tiled)

    rng = random.Random(21)

    def card(n, shapes):
        """See-through card: the shapes (ellipses (cx, cy, rx, ry, rgb)) on a clear background."""
        px = bytearray(n * n * 4)
        for cx, cy, rx, ry, rgb in shapes:
            for y in range(max(0, int(cy - ry)), min(n, int(cy + ry) + 1)):
                for x in range(max(0, int(cx - rx)), min(n, int(cx + rx) + 1)):
                    if ((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2 <= 1:
                        px[(y * n + x) * 4:(y * n + x) * 4 + 4] = bytes((*rgb, 255))
        return bytes(px)

    def leafy(n, inside, count, colours):
        shapes = []
        while len(shapes) < count:
            x, y = rng.uniform(0, n), rng.uniform(0, n)
            if inside(x, y):
                c = rng.choice(colours)
                k = rng.uniform(0.8, 1.15)
                shapes.append((x, y, rng.uniform(2.0, 3.5), rng.uniform(1.4, 2.4), tuple(min(255, int(v * k)) for v in c)))
        return shapes

    greens = [(70, 140, 50), (90, 165, 60), (55, 120, 45), (110, 175, 70)]
    trunk = [(32, y, 2.5, 1.0, (100, 70, 45)) for y in range(40, 64, 2)]
    tex["leaves"] = card(64, trunk + leafy(64, lambda x, y: (x - 32) ** 2 + (y - 26) ** 2 < 26 ** 2, 260, greens))
    tex["fir"] = card(64, [(32, y, 2.0, 1.0, (95, 65, 40)) for y in range(52, 64, 2)]
                      + leafy(64, lambda x, y: y < 56 and abs(x - 32) < (y - 2) * 0.5 * (1.0 if (y // 7) % 2 else 0.8), 240,
                              [(40, 100, 50), (50, 115, 60), (35, 90, 45)]))
    tex["bush"] = card(64, leafy(64, lambda x, y: (x - 32) ** 2 / 30 ** 2 + (y - 40) ** 2 / 22 ** 2 < 1, 220, greens))
    blades = [(x, y, 0.9, 2.5, (80 + rng.randrange(40), 150 + rng.randrange(60), 50))
              for x in range(4, 60, 3) for y in (rng.uniform(28, 56),) if True for _ in range(1)]
    blades += [(b[0] + rng.uniform(-1, 1), b[1] + 3, 0.9, 3.0, b[4]) for b in blades]
    tex["tuft"] = card(64, blades + [(x, 60, 1.2, 4, (70, 140, 50)) for x in range(4, 60, 3)])
    for name, petal in (("flower_red", (230, 70, 80)), ("flower_yellow", (250, 215, 70)), ("flower_violet", (150, 115, 230))):
        stems = [(x, y, 0.8, 7.0, (70, 140, 50)) for x, y in ((16, 50), (32, 46), (48, 52), (24, 56), (40, 57))]
        heads = [s for x, y in ((16, 43), (32, 39), (48, 45)) for s in
                 [(x + dx, y + dy, 3.0, 3.0, petal) for dx, dy in ((-3, 0), (3, 0), (0, -3), (0, 3))]
                 + [(x, y, 2.0, 2.0, (255, 235, 120))]]
        tex[name] = card(64, stems + heads + blades[::3])
    for name in CARDS:
        tex[name] = (64, tex[name], "clamp", True)
    return tex


class Style:
    """The materials of a look: (texture or None, palette colour, card?) -> material id, made once each. A textured
    material shows its texture as it is (only a node's tint multiplies it), so each colour a texture is used in is a
    texture of its own: the pixels times the colour (as an artist would paint a red and a blue roof)."""

    def __init__(self, e, textures):
        self.e, self.specs, self.cache, self.made = e, textures, {}, {}

    def texture(self, name, colour):
        key = (name, colour)
        if key not in self.made:
            size, rgba, wrap, mipmaps = self.specs[name]
            if colour != P.WHITE:
                r, g, b = PALETTE[3 * colour:3 * colour + 3]
                px = bytearray(rgba)
                px[0::4] = bytes(v * r // 255 for v in rgba[0::4])
                px[1::4] = bytes(v * g // 255 for v in rgba[1::4])
                px[2::4] = bytes(v * b // 255 for v in rgba[2::4])
                rgba = bytes(px)
            self.made[key] = self.e.create_texture(size, size, rgba, wrap=wrap, mipmaps=mipmaps)
        return self.made[key]

    def material(self, tex, colour, cutout=False):
        key = (tex, colour, cutout)
        if key not in self.cache:
            M = ae.Material
            if tex is None and colour in GLOWS:
                m = M(shading=ae.Shading.UNLIT, palette_index=colour, emissive=1.0)
            elif tex is None:
                m = M(color=ae.ColorSource.PALETTE, palette_index=colour)
            else:
                m = M(color=ae.ColorSource.TEXTURE, texture=self.texture(tex, colour))
                if cutout:
                    m.alpha_mode, m.double_sided = ae.AlphaMode.CUTOUT, True
            self.cache[key] = self.e.create_material(m)
        return self.cache[key]


# ---- geometry ----------------------------------------------------------------------------------------------------

def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


class Geo:
    """Triangles with a palette colour and a texture name each (None: the colour alone), built up from parts. As a
    mesh: flat (no textures: the triangles' palette colours, a self-lit part for the GLOWS) or textured (one part per texture and colour,
    uv planar: tiled at TILE metres a repeat, or stretched over the face)."""

    def __init__(self):
        self.p, self.uv, self.tris = [], [], []     # per vertex position, uv; per triangle (colour, texture, cutout)

    def quad(self, corners, colour, tex=None, outward=None, uvs=None, cutout=False):
        a, b, c, d = corners
        if outward is not None and sum(x * y for x, y in zip(_cross(_sub(b, a), _sub(c, a)), outward)) < 0:
            a, b, c, d = d, c, b, a
            if uvs:
                uvs = uvs[::-1]
        uvs = uvs or self._planar((a, b, c, d), tex)
        for tri in ((0, 1, 2), (0, 2, 3)):
            for k in tri:
                self.p.append((a, b, c, d)[k])
                self.uv.append(uvs[k])
            self.tris.append((colour, tex, cutout))
        return self

    def tri(self, a, b, c, colour, tex=None, outward=None):
        if outward is not None and sum(x * y for x, y in zip(_cross(_sub(b, a), _sub(c, a)), outward)) < 0:
            b, c = c, b
        uvs = self._planar((a, b, c), tex)
        for k, v in enumerate((a, b, c)):
            self.p.append(v)
            self.uv.append(uvs[k])
        self.tris.append((colour, tex, False))
        return self

    @staticmethod
    def _planar(pts, tex):
        n = _cross(_sub(pts[1], pts[0]), _sub(pts[2], pts[0]))
        ax = max(range(3), key=lambda k: abs(n[k]))
        s_axis, t_axis = {0: (2, 1), 1: (0, 2), 2: (0, 1)}[ax]
        st = [(p[s_axis], p[t_axis]) for p in pts]
        tile = TILE.get(tex)
        if tile:
            return [(s / tile, -t / tile) for s, t in st]
        s0, s1 = min(s for s, _ in st), max(s for s, _ in st)
        t0, t1 = min(t for _, t in st), max(t for _, t in st)
        return [((s - s0) / max(s1 - s0, 1e-6), (t1 - t) / max(t1 - t0, 1e-6)) for s, t in st]

    def box(self, sx, sy, sz, colour, centre=(0.0, 0.0, 0.0), tex=None):
        cx, cy, cz = centre
        x0, x1, y0, y1, z0, z1 = cx - sx / 2, cx + sx / 2, cy - sy / 2, cy + sy / 2, cz - sz / 2, cz + sz / 2
        faces = [((x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0), (0, 0, -1)),
                 ((x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1), (0, 0, 1)),
                 ((x0, y0, z0), (x0, y0, z1), (x0, y1, z1), (x0, y1, z0), (-1, 0, 0)),
                 ((x1, y0, z0), (x1, y0, z1), (x1, y1, z1), (x1, y1, z0), (1, 0, 0)),
                 ((x0, y1, z0), (x1, y1, z0), (x1, y1, z1), (x0, y1, z1), (0, 1, 0)),
                 ((x0, y0, z0), (x1, y0, z0), (x1, y0, z1), (x0, y0, z1), (0, -1, 0))]
        for *corners, out in faces:
            self.quad(corners, colour, tex, out)
        return self

    def roof(self, w, d, h, colour, gable, y0, tex=None, gable_tex=None, overhang=0.35):
        """A gable roof over a w x d footprint from height y0, its ridge along x; gable: the end walls' colour."""
        x, z = w / 2 + overhang, d / 2 + overhang
        top = y0 + h
        L = math.hypot(z, h) / (TILE.get(tex) or 1.0)
        U = 2 * x / (TILE.get(tex) or 1.0)
        self.quad([(-x, y0, -z), (x, y0, -z), (x, top, 0), (-x, top, 0)], colour, tex, (0, z, -h),
                  [(0, L), (U, L), (U, 0), (0, 0)])
        self.quad([(-x, y0, z), (x, y0, z), (x, top, 0), (-x, top, 0)], colour, tex, (0, z, h),
                  [(0, L), (U, L), (U, 0), (0, 0)])
        self.quad([(-x, y0, -z), (x, y0, -z), (x, y0, z), (-x, y0, z)], colour, tex, (0, -1, 0))
        self.tri((-w / 2, y0, -d / 2), (-w / 2, y0, d / 2), (-w / 2, top, 0), gable, gable_tex, (-1, 0, 0))
        self.tri((w / 2, y0, -d / 2), (w / 2, y0, d / 2), (w / 2, top, 0), gable, gable_tex, (1, 0, 0))
        return self

    def cylinder(self, r, h, colour, y0=0.0, segments=8, tex=None):
        tile = TILE.get(tex) or 1.0
        for s in range(segments):
            u0, u1 = 2 * math.pi * s / segments, 2 * math.pi * (s + 1) / segments
            a, b = (r * math.cos(u0), y0, r * math.sin(u0)), (r * math.cos(u1), y0, r * math.sin(u1))
            c, d = (b[0], y0 + h, b[2]), (a[0], y0 + h, a[2])
            ua, ub = u0 * r / tile, u1 * r / tile
            mid = ((a[0] + b[0]) / 2, 0, (a[2] + b[2]) / 2)
            self.quad([a, b, c, d], colour, tex, mid, [(ua, h / tile), (ub, h / tile), (ub, 0), (ua, 0)])
        return self

    def cone(self, r, h, colour, y0=0.0, segments=10):
        for s in range(segments):
            u0, u1 = 2 * math.pi * s / segments, 2 * math.pi * (s + 1) / segments
            a, b = (r * math.cos(u0), y0, r * math.sin(u0)), (r * math.cos(u1), y0, r * math.sin(u1))
            self.tri(a, b, (0.0, y0 + h, 0.0), colour, None, ((a[0] + b[0]) / 2, h * 0.3, (a[2] + b[2]) / 2))
            self.tri(a, b, (0.0, y0, 0.0), colour, None, (0, -1, 0))
        return self

    def ball(self, r, colour, centre, rings=5, segments=8):
        cx, cy, cz = centre
        pt = lambda ring, s: (cx + r * math.sin(math.pi * ring / rings) * math.cos(2 * math.pi * s / segments),  # noqa: E731
                              cy + r * math.cos(math.pi * ring / rings),
                              cz + r * math.sin(math.pi * ring / rings) * math.sin(2 * math.pi * s / segments))
        for ring in range(rings):
            for s in range(segments):
                a, b, c, d = pt(ring, s), pt(ring, s + 1), pt(ring + 1, s + 1), pt(ring + 1, s)
                out = _sub(((a[0] + c[0]) / 2, (a[1] + c[1]) / 2, (a[2] + c[2]) / 2), centre)
                if ring == 0:
                    self.tri(a, c, d, colour, None, out)
                elif ring == rings - 1:
                    self.tri(a, b, c, colour, None, out)
                else:
                    self.quad([a, b, c, d], colour, None, out)
        return self

    def cross(self, w, h, tex, centre=(0.0, 0.0, 0.0), quads=2, yaw=0.0, colour=1):
        """Crossed cards: `quads` upright w x h quads through a vertical axis at `centre` (bottom), evenly turned;
        a see-through texture over each (CUTOUT, double-sided)."""
        cx, cy, cz = centre
        for k in range(quads):
            a = yaw + math.pi * k / quads
            dx, dz = math.cos(a) * w / 2, math.sin(a) * w / 2
            self.quad([(cx - dx, cy, cz - dz), (cx + dx, cy, cz + dz), (cx + dx, cy + h, cz + dz), (cx - dx, cy + h, cz - dz)],
                      colour, tex, None, [(0, 1), (1, 1), (1, 0), (0, 0)], cutout=True)
        return self

    @property
    def triangles(self):
        return len(self.tris)

    _glow = {}

    @staticmethod
    def glow_material(e):
        """Self-lit, the mesh's own colours (one for every flat mesh)."""
        if id(e) not in Geo._glow:
            Geo._glow[id(e)] = e.create_material(ae.Material(shading=ae.Shading.UNLIT, emissive=1.0))
        return Geo._glow[id(e)]

    def mesh(self, e, style=None):
        """flat (style None): palette colours, textures ignored; else a part per (texture, colour) in `style`."""
        if style is None:
            # the lights last, as a part of their own with a self-lit material (the colours still the mesh's)
            order = sorted(range(len(self.tris)), key=lambda t: self.tris[t][0] in GLOWS)
            lit = sum(1 for c, _, _ in self.tris if c not in GLOWS)
            pos = array("f", [c for t in order for v in self.p[3 * t:3 * t + 3] for c in v]).tobytes()
            subs = [(0, lit, 0)] + ([(lit, len(order) - lit, Geo.glow_material(e))] if lit < len(order) else [])
            return e.create_mesh(ae.Mesh(pos, array("H", range(3 * len(order))).tobytes(),
                                         tri_palette=bytes(FLAT_OF.get(t, c) if c == P.WHITE else c
                                                           for c, t, _ in (self.tris[k] for k in order)),
                                         submeshes=subs))
        order = sorted(range(len(self.tris)), key=lambda t: (str(self.tris[t][1]), self.tris[t][0], self.tris[t][2]))
        p, uv, subs = [], [], []
        for t in order:
            colour, tex, cutout = self.tris[t]
            mat = style.material(tex, colour, cutout)
            if subs and subs[-1][2] == mat:
                subs[-1][1] += 1
            else:
                subs.append([len(p) // 9, 1, mat])
            for k in range(3):
                p += self.p[3 * t + k]
                uv += self.uv[3 * t + k]
        return e.create_mesh(ae.Mesh(array("f", p).tobytes(), array("H", range(len(p) // 3)).tobytes(),
                                     uv=array("f", uv).tobytes(), submeshes=[tuple(s) for s in subs]))


# ---- what the town is made of --------------------------------------------------------------------------------------

def house(rng):
    """A house facing -Z (its door): a base, walls, corner posts, windows with frames and sills on every side, a gable
    roof and a chimney; one or two storeys."""
    g = Geo()
    w, d = rng.uniform(5.0, 7.0), rng.uniform(4.5, 6.0)
    storeys = rng.choice((1, 2, 2))
    h = 2.8 * storeys
    brick = rng.random() < 0.35
    wall = P.WHITE if brick else rng.choice((P.CREAM, P.TAN, P.LIGHT_GREY, P.PINK, P.NEAR_WHITE))
    wall_tex = "brick" if brick else "plaster"
    trim = rng.choice((P.BROWN, P.CHARCOAL, P.SLATE))
    roof = rng.choice((P.RED, P.BROWN, P.SLATE, P.NAVY, P.CORAL))
    g.box(w + 0.3, 0.4, d + 0.3, P.STONE, (0, 0.2, 0), "stone")
    g.box(w, h, d, wall, (0, 0.4 + h / 2, 0), wall_tex)
    for sx in (-1, 1):
        for sz in (-1, 1):
            g.box(0.25, h, 0.25, trim, (sx * w / 2, 0.4 + h / 2, sz * d / 2), "wood")
    g.box(1.1, 2.1, 0.12, P.WHITE, (0, 0.4 + 1.05, -d / 2 - 0.05), "door")
    g.box(1.4, 0.15, 0.6, P.STONE, (0, 0.47, -d / 2 - 0.35), "stone")

    def window(cx, cy, cz, facing_x):
        size = (0.12, 1.0, 0.9) if facing_x else (0.9, 1.0, 0.12)
        frame = (0.14, 1.2, 1.1) if facing_x else (1.1, 1.2, 0.14)
        out = 0.03 if cx > 0 or cz > 0 else -0.03
        g.box(*frame, trim, (cx + (out if facing_x else 0), cy, cz + (0 if facing_x else out)), "wood")
        g.box(*size, P.WHITE, (cx + (2 * out if facing_x else 0), cy, cz + (0 if facing_x else 2 * out)), "glass")
        g.box(*((0.3, 0.1, 1.2) if facing_x else (1.2, 0.1, 0.3)), P.STONE,
              (cx + (3 * out if facing_x else 0), cy - 0.6, cz + (0 if facing_x else 3 * out)), "stone")

    for s in range(storeys):
        y = 0.4 + 2.8 * s + 1.6
        for x in (-w / 3, w / 3):
            if s or abs(x) > 0.9:
                window(x, y, -d / 2, False)
            window(x, y, d / 2, False)
        window(-w / 2, y, 0, True)
        window(w / 2, y, 0, True)
    g.roof(w, d, rng.uniform(1.6, 2.4), roof, wall, 0.4 + h, "roof", wall_tex)
    cx = rng.choice((-1, 1)) * w * 0.28
    g.box(0.6, 1.8, 0.6, P.WHITE, (cx, 0.4 + h + 1.2, d * 0.18), "brick")
    g.box(0.75, 0.15, 0.75, P.CHARCOAL, (cx, 0.4 + h + 2.1, d * 0.18), "stone")
    return g, (cx, 0.4 + h + 2.2, d * 0.18)


def church():
    g = Geo()
    g.box(9.5, 0.5, 15.5, P.STONE, (0, 0.25, 0), "stone")
    g.box(9.0, 7.0, 15.0, P.LIGHT_GREY, (0, 4.0, 0), "stone")
    first = len(g.p)
    g.roof(15.0, 9.0, 4.0, P.SLATE, P.LIGHT_GREY, 7.5, "roof", "stone")   # made along x, turned to run along z
    for v in range(first, len(g.p)):
        x, y, z = g.p[v]
        g.p[v] = (z, y, -x)
    for k in range(5):                                                      # tall windows down both sides
        z = -5.6 + 2.8 * k
        for sx in (-1, 1):
            g.box(0.15, 3.2, 1.0, P.CHARCOAL, (sx * 4.55, 4.2, z), "stone")
            g.box(0.1, 2.8, 0.7, P.VIOLET, (sx * 4.6, 4.2, z), "glass")
    g.box(4.0, 14.0, 4.0, P.LIGHT_GREY, (0, 7.0, -9.0), "stone")           # the tower in front
    for y in (6.0, 10.0):
        for sx, sz in ((0, -2.05), (2.05, 0), (-2.05, 0)):
            g.box(0.9 if sz else 0.12, 1.6, 0.12 if sz else 0.9, P.CHARCOAL, (sx, y, -9.0 + sz), "glass")
    g.box(4.6, 0.5, 4.6, P.STONE, (0, 14.2, -9.0), "stone")
    for s in range(12):                                                     # the spire
        u0, u1 = 2 * math.pi * s / 12, 2 * math.pi * (s + 1) / 12
        a, b = (2.6 * math.cos(u0), 14.45, -9.0 + 2.6 * math.sin(u0)), (2.6 * math.cos(u1), 14.45, -9.0 + 2.6 * math.sin(u1))
        g.tri(a, b, (0.0, 21.5, -9.0), P.SLATE, "roof", ((a[0] + b[0]) / 2, 1.0, (a[2] + b[2]) / 2 + 9.0))
    g.box(1.8, 3.0, 0.3, P.WHITE, (0, 1.9, -11.05), "door")
    return g


def tree(kind, cards):
    g = Geo()
    if kind == 0:     # a fir
        g.cylinder(0.25, 1.4, P.WHITE, tex="bark")
        if cards:
            g.cross(3.6, 5.6, "fir", (0, 0.6, 0), quads=3)
        else:
            for k, (r, y) in enumerate(((1.8, 1.0), (1.4, 2.4), (1.0, 3.7))):
                g.cone(r, 2.0, P.FOREST if k % 2 else P.GREEN, y, 12)
    elif kind == 1:   # a round tree
        g.cylinder(0.3, 2.4, P.WHITE, tex="bark")
        if cards:
            for (cx, cy, cz, s), yaw in zip(((0, 1.9, 0, 3.8), (0.9, 1.6, 0.5, 2.6), (-0.8, 1.7, -0.6, 2.8)), (0.0, 0.5, 1.1)):
                g.cross(s, s, "leaves", (cx, cy, cz), quads=2, yaw=yaw)
        else:
            for cx, cy, cz, r in ((0, 3.6, 0, 1.8), (0.9, 3.0, 0.5, 1.2), (-0.8, 3.2, -0.6, 1.3)):
                g.ball(r, P.GRASS if cx else P.GREEN, (cx, cy, cz), 6, 10)
    else:             # a slim poplar
        g.cylinder(0.2, 1.6, P.WHITE, tex="bark")
        if cards:
            g.cross(2.0, 5.0, "leaves", (0, 1.4, 0), quads=3)
        else:
            g.ball(1.0, P.LIME, (0, 3.8, 0), 7, 8)
            g.p = [(x, 3.8 + (y - 3.8) * 2.4 if y > 1.7 else y, z) for x, y, z in g.p]
    return g


def lamp():
    g = Geo()
    g.cylinder(0.09, 3.6, P.CHARCOAL)
    g.box(0.8, 0.08, 0.08, P.CHARCOAL, (0.35, 3.5, 0))
    g.box(0.36, 0.45, 0.36, P.GLOW_YELLOW, (0.7, 3.2, 0))
    g.box(0.46, 0.08, 0.46, P.CHARCOAL, (0.7, 3.45, 0))
    return g


def fence():
    return (Geo().box(0.1, 1.0, 0.1, P.BROWN, (-1.2, 0.5, 0), "wood").box(0.1, 1.0, 0.1, P.BROWN, (1.2, 0.5, 0), "wood")
            .box(2.5, 0.08, 0.06, P.TAN, (0, 0.75, 0), "wood").box(2.5, 0.08, 0.06, P.TAN, (0, 0.4, 0), "wood"))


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
    """The flat look's grass and flowers: a 64 x 16 atlas of four 16 x 16 cards (upright billboards)."""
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
                put(bx + (16 - y) * (blade % 3 - 1) // 6, y, (60 + rng.randrange(40), 150 + rng.randrange(60), 50))
            if head is not None:
                for dx, dy in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
                    put(bx + (16 - top) * (blade % 3 - 1) // 6 + dx, top - 1 + dy, head if (dx or dy) else (255, 240, 120))
    tex = e.create_texture(W, 16, bytes(px))
    return tex, [(k * 16 / W, 0.0, (k + 1) * 16 / W, 1.0) for k in range(4)]


# ---- the game ------------------------------------------------------------------------------------------------------

class Town:
    def __init__(self, detail=1.0, blocks=7, look="cards", tour=False, bench=None, bench_frames=300):
        self.detail, self.blocks, self.look, self.tour = detail, blocks | 1, look, tour or bool(bench)
        self.bench, self.bench_frames, self.frame = bench, bench_frames, 0
        if bench:
            self.detail, self.look = bench[0]

    def init(self, e):
        self.e, self.t, self.show_stats = e, 0.0, True
        kit.environment(e, "day")
        e.frame.fog_near, e.frame.fog_full = 45.0, 88.0
        self.rng = random.Random(1)
        self.textures = make_textures(e)
        self.styles = {"flat": None, "textured": Style(e, self.textures), "cards": Style(e, self.textures)}
        self.kits = {}
        M = ae.Material
        tex, cards = foliage_atlas(e)
        cut = dict(shading=ae.Shading.UNLIT, color=ae.ColorSource.TEXTURE, texture=tex, alpha_mode=ae.AlphaMode.CUTOUT)
        self.billboard_cards = [e.create_mesh(kit.sprite(0.9, 0.9, e.create_material(M(**cut, uv_rect=r)))) for r in cards]
        glow = e.create_material(M(shading=ae.Shading.UNLIT, color=ae.ColorSource.TEXTURE, texture=kit.glow_texture(e),
                                   alpha_mode=ae.AlphaMode.ADD, opacity=0.7,
                                   depth_offset=0.45))  # in front of the lantern (half-diagonal with the cap ~0.35 m)
        self.glow = e.create_mesh(kit.sprite(1.4, 1.4, glow, pivot=(0.5, 0.5)))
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
        self.npc_meshes = [{n: g.mesh(e) for n, g in walker(c).items()}
                           for c in ((P.RED, P.NAVY, P.TAN), (P.TEAL, P.BROWN, P.CREAM), (P.ORANGE, P.SLATE, P.TAN),
                                     (P.VIOLET, P.CHARCOAL, P.CREAM), (P.YELLOW, P.BLUE, P.TAN))]
        pack = PackWriter()
        pack.add_rig("walker", walker_rig())
        self.rig = e.load_rigs(pack.bytes())["walker"]
        self.w = e.world
        self.cam = None
        self.build(self.detail, self.look)
        span = self.n * PITCH
        self.attach_camera((0.0, 9.0, -span / 2 - 6.0), 0.0, -0.3)

    def kit_for(self, look):
        """The meshes of a look, made the first time it's shown."""
        if look in self.kits:
            return self.kits[look]
        e, style, cards = self.e, self.styles[look], look == "cards"
        rng = random.Random(1)
        houses = [house(rng) for _ in range(6)]
        k = {"house": [(g.mesh(e, style), chimney) for g, chimney in houses],
             "house_tris": [g.triangles for g, _ in houses],
             "church": church().mesh(e, style), "church_tris": church().triangles,
             "trees": [tree(n, cards).mesh(e, style) for n in range(3)],
             "tree_tris": [tree(n, cards).triangles for n in range(3)],
             "fence": fence().mesh(e, style), "lamp": lamp().mesh(e, style)}
        if cards:
            k["bush"] = Geo().cross(1.8, 1.3, "bush", quads=3).mesh(e, style)
            k["plants"] = [Geo().cross(0.9, 0.7, "tuft").mesh(e, style)] + [
                Geo().cross(0.7, 0.7, f"flower_{c}").mesh(e, style) for c in ("red", "yellow", "violet")]
        else:
            k["bush"] = Geo().ball(0.8, P.FOREST, (0, 0.45, 0), 4, 7).mesh(e, style)
            k["plants"] = self.billboard_cards
        if style is None:
            k["ground"] = e.create_mesh(kit.plane(400.0, 400.0, P.GRASS, 1))
        else:
            k["ground"] = Geo().quad([(-200, 0, -200), (200, 0, -200), (200, 0, 200), (-200, 0, 200)], P.WHITE, "grass",
                                     (0, 1, 0)).mesh(e, style)
        self.kits[look] = k
        return k

    def street(self, length, width, along_x):
        """A street (or the square) at its real size, so its cobbles tile and don't stretch."""
        key = (round(length, 2), round(width, 2), along_x, self.look)
        if key not in self.streets:
            sx, sz = (length, width) if along_x else (width, length)
            g = Geo().box(sx, 0.04, sz, P.STONE, (0, 0, 0), "cobble")
            self.streets[key] = g.mesh(self.e, self.styles[self.look])
        return self.streets[key]

    def attach_camera(self, position, yaw, pitch):
        cam = self.w.camera
        cam.far, cam.fov_x = 90.0, math.radians(75)
        cam.position, cam.yaw, cam.pitch = position, yaw, pitch
        self.cam = cam
        self.fly = kit.FlyCamera(cam, speed=10.0, look_speed=1.6, min_pitch=-1.3, max_pitch=1.3, level=True)

    def build(self, detail, look):
        """The town: blocks x blocks of four houses each (the square in the middle), and per block, times `detail`,
        3 trees, 4 bushes, 30 grass and flower plants and 0.75 NPC."""
        w, rng = self.w, random.Random(2)
        keep = (self.cam.position, self.cam.yaw, self.cam.pitch) if self.cam is not None else None
        w.clear()                                  # clear() takes the camera too: keep where it was
        if keep is not None:
            self.attach_camera(*keep)
        self.detail, self.look = detail, look
        self.streets = getattr(self, "streets", {})
        k = self.kit_for(look)
        n = self.n = self.blocks
        w.spawn(k["ground"])
        span = n * PITCH
        off = -span / 2
        for i in range(n + 1):                     # streets, both ways
            c = off + i * PITCH - STREET / 2
            w.spawn(self.street(span + STREET, STREET, False), position=(c, 0.0, 0.0))
            w.spawn(self.street(span + STREET, STREET, True), position=(0.0, 0.0, c))
            for j in range(n + 1):                 # a lamp at every other crossing
                if (i + j) % 2 == 0:
                    lamp_node = w.spawn(k["lamp"], position=(c + 2.2, 0.0, off + j * PITCH - STREET / 2 + 2.2),
                                        yaw=rng.uniform(0, 6.3))
                    # the glow's colour is the node's tint (a texture material's colour is its texture): a deeper
                    # yellow than the lantern's GLOW_YELLOW, so the lantern under it stays warm instead of white
                    w.spawn(self.glow, parent=lamp_node, position=(0.7, 3.2, 0.0), billboard="full", tint=P.YELLOW)
        self.houses = 0
        for bx in range(n):
            for bz in range(n):
                cx, cz = off + bx * PITCH + BLOCK / 2, off + bz * PITCH + BLOCK / 2
                if bx == n // 2 and bz == n // 2:
                    w.spawn(k["church"], position=(cx, 0.0, cz + 2.0))
                    w.spawn(self.street(BLOCK, BLOCK, True), position=(cx, 0.0, cz))
                    w.spawn_emitter(self.fountain, position=(cx, 0.3, cz - 7.0), rate=90, seed=5)
                    continue
                self.block(k, cx, cz, rng)
        self.npcs = []
        for i in range(round(0.75 * detail * n * n)):
            x, z = self.crossing(rng.randrange(n + 1), rng.randrange(n + 1))
            node = w.spawn_rig(self.rig, position=(x, 0.0, z), meshes=self.npc_meshes[i % len(self.npc_meshes)])
            node.animator.play("walk", speed=170.0)
            node.animator.phase = rng.uniform(0, 256)
            self.npcs.append([node, (x, z), self.next_target((x, z), rng), rng.uniform(0.85, 1.15)])

    def block(self, k, cx, cz, rng):
        w, d = self.w, self.detail
        billboards = self.look != "cards"
        for sx, sz in ((-1, -1), (1, -1), (-1, 1), (1, 1)):          # a house at each corner, its door to the street
            mesh, chimney = k["house"][rng.randrange(6)]
            node = w.spawn(mesh, position=(cx + sx * 5.0, 0.0, cz + sz * 5.3), yaw=0.0 if sz < 0 else math.pi)
            self.houses += 1
            if rng.random() < 0.3:
                w.spawn_emitter(self.smoke, parent=node, position=chimney, rate=3, seed=rng.randrange(1000))
        for _ in range(round(3 * d)):
            w.spawn(k["trees"][rng.randrange(3)], position=(cx + rng.uniform(-8, 8), 0.0, cz + rng.uniform(-1.5, 1.5)),
                    yaw=rng.uniform(0, 6.3), scale=rng.uniform(0.8, 1.2))
        for _ in range(round(4 * d)):
            w.spawn(k["bush"], position=(cx + rng.uniform(-9, 9), 0.0, cz + rng.uniform(-9, 9)), yaw=rng.uniform(0, 6.3),
                    scale=rng.uniform(0.7, 1.3))
        for f in range(8):                                            # garden fences along the middle
            w.spawn(k["fence"], position=(cx - 8.75 + 2.5 * f, 0.0, cz + (2.6 if f % 2 else -2.6)))
        for _ in range(round(30 * d)):                                # grass and flowers
            plant = 0 if rng.random() < 0.7 else 1 + rng.randrange(3)
            pos = (cx + rng.uniform(-9.5, 9.5), 0.0, cz + rng.uniform(-9.5, 9.5))
            yaw, scale = rng.uniform(0, 6.3), rng.uniform(0.7, 1.2)    # (drawn either way: the same town in every look)
            if billboards:
                w.spawn(k["plants"][plant], position=pos, billboard="upright", scale=scale)
            else:
                w.spawn(k["plants"][plant], position=pos, yaw=yaw, scale=scale)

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
            self.build(levels[(levels.index(self.detail) + 1) % len(levels)] if self.detail in levels else 1.0, self.look)
        if pressed & ae.EAST:
            self.build(self.detail, LOOKS[(LOOKS.index(self.look) + 1) % len(LOOKS)])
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
        """Bench: each (detail, look) for WARM frames, then bench_frames frames between two waits for the GPU
        (e.finish), in the runtime's own loop (ae.run --headless: a step a frame, as fast as it goes)."""
        span = WARM + self.bench_frames + 1
        k, local = divmod(self.frame, span)
        self.frame += 1
        if k >= len(self.bench):
            return
        if local == 0 and k > 0:
            self.build(*self.bench[k])
        elif local == WARM:
            e.finish()
            self.samples, self.t0 = [], time.perf_counter()
        elif local == span - 1:
            e.finish()
            ms = (time.perf_counter() - self.t0) * 1000.0 / self.bench_frames
            avg = lambda i: sum(x[i] for x in self.samples) / max(1, len(self.samples))  # noqa: E731
            print("%-9s %6g %6d %5d %9.2f %6.1f %6.0f %7.0f %6.0f %7.2f %6.2f"
                  % (self.look, self.detail, self.w.count, len(self.npcs), ms, 1000 / ms, avg(0), avg(1), avg(2), avg(3),
                     avg(4)), flush=True)

    def render(self, e, alpha):
        s = e.stats
        if self.bench:
            if self.frame == 0:
                print(f"{'look':<9} {'detail':>6} {'nodes':>6} {'npcs':>5} {'ms/frame':>9} {'fps':>6} {'draws':>6} "
                      f"{'tris':>7} {'inst':>6} {'cpu ms':>7} {'py ms':>6}", flush=True)
            self.bench_tick(e)
            if hasattr(self, "samples"):
                self.samples.append((s["draws"], s["triangles"], s["instances"], s["cpu_ms"], getattr(self, "update_ms", 0.0)))
        if not self.show_stats:
            return
        lines = [f"TOWN  {self.look.upper()}  DETAIL x{self.detail:g}  {self.houses} HOUSES  {len(self.npcs)} NPCS",
                 f"DRAWS {s['draws']}  TRIS {s['triangles']}  INST {s['instances']}  CULLED {s['culled']}",
                 f"CPU {s['cpu_ms']:.1f} MS  PY {getattr(self, 'update_ms', 0.0):.1f} MS  START: DETAIL  EAST: LOOK"]
        for k, text in enumerate(lines):
            kit.say(e, 6, 6 + 10 * k, text)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--detail", type=float, default=1.0)
    parser.add_argument("--blocks", type=int, default=7)
    parser.add_argument("--look", choices=LOOKS, default="cards")
    parser.add_argument("--tour", action="store_true")
    parser.add_argument("--bench", action="store_true")
    parser.add_argument("--bench-frames", type=int, default=300)
    parser.add_argument("--bench-details", default="1,2,4")
    parser.add_argument("--bench-looks", default=",".join(LOOKS))
    args = parser.parse_args(ae.strip_runtime_flags(sys.argv[1:]))
    argv = sys.argv[1:]
    bench = None
    if args.bench:  # headless, a fixed number of frames: every row's warm-up and timed frames
        bench = [(float(d), look) for d in args.bench_details.split(",") for look in args.bench_looks.split(",")]
        argv = ["--headless", "--frames", str(len(bench) * (WARM + args.bench_frames + 1) + 1), *argv]
    ae.run(Town(args.detail, args.blocks, args.look, args.tour, bench, args.bench_frames), argv=argv,
           title="alia-engine town", app_id="pad.alia.engine.town")


if __name__ == "__main__":
    main()
