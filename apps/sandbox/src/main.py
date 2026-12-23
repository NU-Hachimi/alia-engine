"""alia-engine sandbox: one exhibit per engine feature, a free camera and live stats, for looking at
what the engine draws (PC window, the board, headless screenshots). It uses only the public
alia_engine API (docs/api.md), so it is also an example; each E4 step adds its exhibits here.
Run from apps/sandbox/ (docs/project.md):

    alia run                                     PC window
    alia run --headless --frames 120 --screenshot shot.png
    alia run --logic-hz 10                       interpolation at work
    alia run --logic-hz 10 --no-interpolate      ... and without it
    alia cart && alia install && alia launch     as a cart on the board

Everything but the HUD and the far beacon is a world node (docs/api.md §3): spawned once, changed
in fixed_update, drawn and interpolated by the engine. The beacon goes through draw() each frame,
to show both paths side by side.

Controls (the gamepad; on the PC the keyboard in the platform's layout, docs/api.md §1):
    left stick     move            right stick    look
    L1, R1         down, up        L3             back to the start (and the tilt tray level)
    R3             gyro aiming on / off (turn the machine to look; the motion sensors, docs/api.md §7)
    L2             rumble: a hit (kit.rumble_hit)        R2       rumble: a heartbeat on / off (a looped pattern)
    X (north)      distance fog    Y (west)       ground fog
    A (east)       sun turns       B (south)      help on / off
    START          next palette    SELECT         red overlay (damage flash)
"""

import argparse
import math
import os
import sys
from array import array

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "python"))

import alia_engine as ae  # noqa: E402
import alia_kit as kit  # noqa: E402
from alia_pack import PackWriter  # noqa: E402

MOVE_SPEED, LOOK_SPEED = 8.0, 1.6  # m/s, rad/s
START = ((0.0, 4.0, -24.0), 0.0, -0.1)  # eye, yaw, pitch
SPACING = 3.5
WHITE, SHADOW, DIM = 0xFFFFFFFF, 0x000000C0, 0xB0B8C8FF

# 32-colour palettes (index 0 unused): the sandbox's "Looks".
BASE = [(0, 0, 0), (200, 60, 40), (60, 160, 70), (230, 200, 70), (80, 110, 210), (210, 210, 210), (120, 120, 130),
        (60, 60, 70), (230, 130, 40), (90, 220, 230), (240, 90, 180), (150, 90, 50), (40, 90, 60), (250, 250, 250),
        (255, 220, 120), (130, 200, 255), (95, 150, 80), (78, 125, 66)] + [(128, 128, 128)] * 14
PALETTES = (
    ("DAY", BASE),
    ("DUSK", [(min(255, int(r * 1.1 + 25)), int(g * 0.75), int(b * 0.6 + 20)) for r, g, b in BASE]),
    ("MONO", [(v, v, v) for v in (int(0.3 * r + 0.59 * g + 0.11 * b) for r, g, b in BASE)]),
)
SKIES = {"DAY": (0x5A7FC0, 0xC8D4E0), "DUSK": (0x4A3060, 0xF0A070), "MONO": (0x404040, 0xC0C0C0)}
RED, GREEN, YELLOW, BLUE, LIGHT, GREY, DARK, ORANGE, CYAN, PINK = 1, 2, 3, 4, 5, 6, 7, 8, 9, 10
GRASS, GRASS_DARK = 16, 17
WALKER = 100  # collider user id of the walking rig


def mesh(positions, indices, tri_palette=None, **kw):
    palette = bytes(tri_palette) if tri_palette is not None else None
    return ae.Mesh(array("f", positions).tobytes(), array("H", indices).tobytes(), tri_palette=palette, **kw)


def cube():
    """Unit cube (side 2), counter-clockwise outward faces; triangles 0-3 front/back, 4-7 bottom/top, 8-11 sides."""
    p = [-1, -1, -1, 1, -1, -1, 1, 1, -1, -1, 1, -1, -1, -1, 1, 1, -1, 1, 1, 1, 1, -1, 1, 1]
    i = [0, 3, 2, 0, 2, 1, 4, 5, 6, 4, 6, 7, 0, 1, 5, 0, 5, 4, 2, 3, 7, 2, 7, 6, 1, 2, 6, 1, 6, 5, 0, 4, 7, 0, 7, 3]
    return p, i


def sphere(rings=12, segments=16):
    p, i = [], []
    for r in range(rings + 1):
        v = math.pi * r / rings
        for s in range(segments + 1):
            u = 2 * math.pi * s / segments
            p += [math.sin(v) * math.cos(u), math.cos(v), math.sin(v) * math.sin(u)]
    for r in range(rings):
        for s in range(segments):
            a = r * (segments + 1) + s
            b, c = a + 1, a + segments + 1
            i += [a, b, c, b, c + 1, c]
    return p, i


def ground(n=24, cell=4.0):
    """A checkerboard: both triangles of a cell share a palette colour (flat, lit by the sun). Vertex
    colours can't make a checkerboard: they blend along each cell's diagonal into stripes."""
    p, i, colors = [], [], []
    half = n * cell / 2
    for j in range(n + 1):
        for k in range(n + 1):
            p += [k * cell - half, 0.0, j * cell - half]
    for j in range(n):
        for k in range(n):
            a = j * (n + 1) + k
            i += [a, a + n + 1, a + 1, a + 1, a + n + 1, a + n + 2]
            colors += [GRASS if (j + k) % 2 else GRASS_DARK] * 2
    return p, i, colors


def box(sx, sy, sz, color, centre=(0.0, 0.0, 0.0), faces=None):
    """A box sx x sy x sz around `centre` (so its joint, the origin, can be at an end), in one palette
    colour or per-face colours. Shapes come from the mesh, not from scaling nodes: a non-uniform scale
    under a rotation would shear the children."""
    p, i = cube()
    half = (sx / 2, sy / 2, sz / 2)
    p = [v * half[k % 3] + centre[k % 3] for k, v in enumerate(p)]
    return mesh(p, i, tri_palette=faces or [color] * 12)


def walker_rig():
    """A little figure that walks: legs and arms swing in opposite phase, the hips bob; a "step"
    event at each footfall, with the foot's attach point."""
    legs = {"leg_l": [[30, 0, 0], [0, 0, 0], [-30, 0, 0], [0, 0, 0]],
            "leg_r": [[-30, 0, 0], [0, 0, 0], [30, 0, 0], [0, 0, 0]]}
    arms = {"arm_l": [[-25, 0, 0], [0, 0, 0], [25, 0, 0], [0, 0, 0]],
            "arm_r": [[25, 0, 0], [0, 0, 0], [-25, 0, 0], [0, 0, 0]]}
    return {
        "bones": [{"name": "hips", "parent": None, "offset": [0, 1.0, 0], "mesh": "hips"},
                  {"name": "torso", "parent": "hips", "offset": [0, 0.125, 0], "mesh": "torso",  # on top of the hips
                   "colliders": [{"type": "capsule", "a": [0, 0.15, 0], "b": [0, 0.6, 0], "r": 0.4, "user": WALKER}]},
                  {"name": "head", "parent": "torso", "offset": [0, 0.75, 0], "mesh": "head"},
                  {"name": "leg_l", "parent": "hips", "offset": [0.2, 0, 0], "mesh": "leg"},
                  {"name": "leg_r", "parent": "hips", "offset": [-0.2, 0, 0], "mesh": "leg"},
                  {"name": "arm_l", "parent": "torso", "offset": [0.45, 0.7, 0], "mesh": "arm"},  # at the shoulders
                  {"name": "arm_r", "parent": "torso", "offset": [-0.45, 0.7, 0], "mesh": "arm"},
                  {"name": "forearm_l", "parent": "arm_l", "offset": [0, -0.35, 0], "mesh": "arm"},  # elbows
                  {"name": "forearm_r", "parent": "arm_r", "offset": [0, -0.35, 0], "mesh": "arm"}],
        "attach": {"foot_l": {"bone": "leg_l", "offset": [0, -1.0, 0]}, "foot_r": {"bone": "leg_r", "offset": [0, -1.0, 0]},
                   "hand_l": {"bone": "forearm_l", "offset": [0, -0.35, 0]},
                   "hand_r": {"bone": "forearm_r", "offset": [0, -0.35, 0]}},
        "anims": [{"name": "walk", "loop": True, "keys": 4, "tracks": {**legs, **arms},
                   "root_y": [0.0, 0.06, 0.0, 0.06],
                   "events": [{"phase": 0, "type": "step", "foot": "foot_r"}, {"phase": 128, "type": "step", "foot": "foot_l"}]}],
    }


def at(x, y, z, s=1.0, yaw=0.0):
    c, n = math.cos(yaw) * s, math.sin(yaw) * s
    return (c, 0, n, x, 0, s, 0, y, -n, 0, c, z)


class Sandbox:
    def __init__(self, logic_hz=60.0):
        self.logic_hz = logic_hz

    def init(self, e):
        self.e, self.t, self.help = e, 0.0, True
        self.fog, self.ground_fog, self.sun_turns, self.flash, self.palette = True, True, False, False, 0
        M = ae.Material
        mat = {
            "flat": 0,  # the default material: flat shading, the mesh's palette colours
            "smooth": e.create_material(M(shading=ae.Shading.SMOOTH, palette_index=LIGHT)),
            "vertex": e.create_material(M(shading=ae.Shading.SMOOTH, color=ae.ColorSource.VERTEX)),
            "unlit": e.create_material(M(shading=ae.Shading.UNLIT, palette_index=ORANGE)),
            "glass": e.create_material(M(palette_index=CYAN, alpha_mode=ae.AlphaMode.BLEND, opacity=0.45)),
            "two_sided": e.create_material(M(palette_index=PINK, double_sided=True)),
            "character": e.create_material(M(palette_index=LIGHT, light=ae.Light.CHARACTER)),
            "beacon": e.create_material(M(shading=ae.Shading.UNLIT, palette_index=YELLOW, fog=False)),
        }
        self.glow = M(palette_index=PINK, emissive=0.0)
        mat["glow"] = e.create_material(self.glow)
        cp, ci = cube()
        sp, si = sphere()
        faces = [RED] * 4 + [YELLOW] * 4 + [GREEN] * 4
        gp, gi, gcolors = ground()
        rgb = bytes(c for k in range(len(sp) // 3) for c in (120 + int(120 * sp[3 * k]), 160, 120 + int(120 * sp[3 * k + 2])))
        one = lambda n, m: [(0, n, m)]  # noqa: E731
        self.ground = e.create_mesh(mesh(gp, gi, tri_palette=gcolors))  # default material: flat, lit
        self.cube = e.create_mesh(mesh(cp, ci, tri_palette=faces))
        ns = len(si) // 3
        exhibits = [  # (label, mesh); the list reads left to right on screen (+X is screen-left)
            ("FLAT", self.cube),
            ("SMOOTH", e.create_mesh(mesh(sp, si, submeshes=one(ns, mat["smooth"])))),
            ("VERTEX", e.create_mesh(mesh(sp, si, vertex_rgb=rgb, submeshes=one(ns, mat["vertex"])))),
            ("UNLIT", e.create_mesh(mesh(sp, si, submeshes=one(ns, mat["unlit"])))),
            ("EMISSIVE", e.create_mesh(mesh(sp, si, submeshes=one(ns, mat["glow"])))),
            ("PARTS", e.create_mesh(mesh(cp, ci, tri_palette=faces, submeshes=[(0, 8, 0), (8, 4, mat["unlit"])]))),
            ("CHARACTER", e.create_mesh(mesh(sp, si, submeshes=one(ns, mat["character"])))),
            ("TINT", self.cube),
            ("FADE", self.cube),
            ("GLASS", None),
            ("TWO-SIDED", e.create_mesh(mesh([-1, -1, 0, 1, -1, 0, 0, 1.2, 0], [0, 1, 2], submeshes=one(1, mat["two_sided"])))),
        ]
        glass = e.create_mesh(mesh(cp, ci, submeshes=one(12, mat["glass"])))
        self.beacon = e.create_mesh(mesh(cp, ci, submeshes=one(12, mat["beacon"])))
        self.mat = mat

        w = e.world
        w.spawn(self.ground)
        w.set_ground([0.0] * 4, 2, 100.0, (-50.0, -50.0))  # flat: the crosshair also measures the ground
        self.names = {k + 1: label for k, (label, _) in enumerate(exhibits)} | {WALKER: "WALKER (RIG COLLIDER)"}
        self.aim = None  # (text, hit point) under the crosshair
        self.labels, self.spinning = [], []  # labels: (node or position, height, text)
        for k, (label, m) in enumerate(exhibits):
            x = (len(exhibits) - 1) * SPACING / 2 - k * SPACING
            if label == "GLASS":  # two overlapping see-through cubes: drawn back to front
                self.spinning += [(w.spawn(glass, position=(x + 0.5, 1.2, 0.6), scale=0.7), 0.5),
                                  (w.spawn(glass, position=(x - 0.5, 1.0, -0.6), scale=0.7), -0.4)]
            else:
                node = w.spawn(m, position=(x, 1.2, 0.0), scale=0.9, tint=BLUE if label == "TINT" else None)
                node.collider = ae.sphere((0.0, 0.0, 0.0), 1.1, user=k + 1)  # what the crosshair ray hits
                self.spinning.append((node, 0.5))  # the leaf turns to show its back
                if label == "FADE":
                    self.fading = node
            self.labels.append(((x, 2.7, 0.0), label))
        for k in range(6):  # low cubes beyond the left end, further and further out: they sink into the ground fog
            w.spawn(self.cube, position=(21.0 + 1.5 * k, 0.6, 8.0 + 7 * k), scale=0.6)
        self.labels += [((25.0, 3.2, 26.0), "GROUND FOG"), ((0.0, 8.5, 60.0), "NO FOG (DRAW)")]

        # Hierarchy: a turning base, two arms turning on it and lifting, a ball at the end of each arm.
        base_mesh = e.create_mesh(box(2.4, 0.8, 2.4, 0, faces=faces))
        arm_mesh = e.create_mesh(box(1.8, 0.25, 0.25, RED, (0.9, 0, 0)))  # its joint at one end
        self.base = w.spawn(base_mesh, name="base", position=(-5.0, 0.4, -14.0))
        self.arms = []
        for side in (1, -1):
            pivot = w.spawn(parent=self.base, position=(0.0, 0.6, 0.0))  # an empty node: the arm's joint
            arm = w.spawn(arm_mesh, parent=pivot, yaw=0.0 if side > 0 else math.pi)
            w.spawn(exhibits[1][1], parent=arm, position=(1.8, 0.0, 0.0), scale=0.35)
            self.arms.append((pivot, side))
        self.labels.append(((-5.0, 2.3, -14.0), "HIERARCHY"))

        # Particles (simulated in C++, drawn as one instanced draw per template): glowing balls, a
        # fountain that bounces on the ground and, every 1.5 s, a burst that settles in a new colour.
        # The glow is the ball's material: emissive (full colour whatever the light) and out of both
        # fogs, so the balls stay bright far away. A burst's tint replaces the material's colour.
        bp, bi = sphere(4, 6)  # 48 triangles: a particle is drawn hundreds of times
        glow_ball = e.create_mesh(mesh(bp, bi, submeshes=[(0, len(bi) // 3, e.create_material(
            M(shading=ae.Shading.SMOOTH, palette_index=CYAN, emissive=1.0, fog=False, ground_fog=False)))]))
        fountain = e.particles(glow_ball, lifetime=(2.0, 2.6), speed=(4.0, 5.5), size=(0.05, 0.07),
                               gravity=1.0, shape="cone", angle=0.25, ground="bounce", bounce=0.45,
                               fade_over_life=[(0.75, 0.0), (1.0, 1.0)], max_particles=400)
        debris = e.particles(glow_ball, lifetime=(1.6, 2.2), speed=(1.5, 3.5), velocity=(0, 2.0, 0), size=(0.06, 0.09),
                             rotation=(0, 6.3), spin=(-3, 3), gravity=1.0, shape="hemisphere", radius=0.3, ground="stop",
                             size_over_life=[(0.8, 1.0), (1.0, 0.2)], max_particles=200)
        self.fountain = w.spawn_emitter(fountain, position=(0.5, 0.0, -14.0), rate=80, seed=1)
        self.debris = w.spawn_emitter(debris, position=(0.5, 2.6, -14.0), seed=2)
        self.next_burst, self.burst_tint = 0.0, 0
        self.labels.append(((0.5, 3.4, -14.0), "PARTICLES"))
        # ... and the same fountain as billboards: each particle one sprite (two triangles, not 48) turned to the view,
        # a soft dot (kit.glow_texture) added to what's behind (AlphaMode.ADD: no sorting, still one instanced draw),
        # cyan to blue over its life. Where they overlap, they add up and glow.
        glow = e.create_material(M(shading=ae.Shading.UNLIT, color=ae.ColorSource.TEXTURE, texture=kit.glow_texture(e),
                                   alpha_mode=ae.AlphaMode.ADD, opacity=0.9))
        dot = e.create_mesh(kit.sprite(1.0, 1.0, glow, pivot=(0.5, 0.5)))
        glow_fountain = e.particles(dot, lifetime=(2.0, 2.6), speed=(4.0, 5.5), size=(0.22, 0.3), gravity=1.0,
                                    shape="cone", angle=0.25, ground="bounce", bounce=0.45, tint=CYAN,
                                    tint_over_life=[(0.6, BLUE)], fade_over_life=[(0.6, 0.0), (1.0, 1.0)],
                                    billboard="full", max_particles=400)
        w.spawn_emitter(glow_fountain, position=(-2.3, 0.0, -14.0), rate=80, seed=4)
        self.labels.append(((-2.3, 3.4, -14.0), "BILLBOARD + ADD"))

        # A rig made in code: it walks in a circle, and each footfall (an animation event) leaves a
        # footprint at the foot's attach point that fades and goes.
        limbs = {"hips": box(0.6, 0.25, 0.35, BLUE), "torso": box(0.7, 0.75, 0.4, RED, (0, 0.375, 0)),
                 "head": box(0.4, 0.4, 0.4, LIGHT, (0, 0.2, 0)), "leg": box(0.22, 1.0, 0.22, DARK, (0, -0.5, 0)),
                 "arm": box(0.16, 0.35, 0.16, LIGHT, (0, -0.175, 0))}  # limbs hang from their joints, the torso stands on its
        limb_ids = {name: e.create_mesh(m) for name, m in limbs.items()}
        pack = PackWriter()
        pack.add_rig("walker", walker_rig())
        rig = e.load_rigs(pack.bytes())["walker"]
        self.walker = w.spawn_rig(rig, position=(6.0, 0.0, -14.0), meshes=limb_ids)
        self.walker.animator.play("walk", speed=160.0)  # phase units per second: about 0.6 strides per second
        # Rigid IK on top of the walk: the head follows the camera (within 70 degrees), the right hand
        # reaches for a ball bobbing in front of it, blending in and out of the arm swing.
        self.walker.look_at("head", w.camera, max_angle=math.radians(70))
        self.ball = w.spawn(exhibits[1][1], parent=self.walker, position=(-0.55, 1.6, 0.45), scale=0.12)
        self.reach = self.walker.two_bone("arm_r", "forearm_r", "hand_r", self.ball, pole=(0, 0, -1))
        self.footprint = e.create_mesh(mesh([-0.15, 0.02, -0.25, 0.15, 0.02, -0.25, 0.15, 0.02, 0.25, -0.15, 0.02, 0.25],
                                            [0, 3, 2, 0, 2, 1], tri_palette=[DARK, DARK]))
        self.prints = []  # (node, age)
        self.labels.append(((6.0, 3.1, -14.0), "RIG + EVENTS + IK"))

        self.textures(e, w)
        self.motion(e, w)
        self.sprites(e, w)
        self.imported(e, w)
        self.heartbeat, self.beating, self.hit_until = False, False, 0.0  # rumble (docs/api.md §7): L2, R2

        cam = w.camera
        cam.position, cam.yaw, cam.pitch, cam.fov_x, cam.far = START[0], START[1], START[2], math.radians(75), 90.0
        self.cam = cam
        self.fly = kit.FlyCamera(cam, speed=MOVE_SPEED, look_speed=LOOK_SPEED, min_pitch=-1.3, max_pitch=1.3, level=True)
        self.apply_look()

    def textures(self, e, w):
        """Textured materials (docs/textures.md T2), to the right of the hierarchy: a crate (lit like any colour), the
        same grey texture tinted twice, a bush of crossed CUTOUT cards, a tiled floor (wrap 'repeat'), and a screen
        whose texture changes every frame (tex.update). The textures are made in code: no files."""
        M, T = ae.Material, ae.ColorSource.TEXTURE

        def image(n, fn):
            return bytes(b for y in range(n) for x in range(n) for b in fn(x, y))

        def planks(x, y):  # 16x16 wood: boards, a darker frame, nail dots
            edge = x in (0, 15) or y in (0, 15)
            seam = y % 5 == 0
            nail = (x in (2, 13)) and (y % 5 == 2)
            v = 70 if edge else 95 if seam or nail else 150 + (x * 7 + y * 3) % 23
            return (v, int(v * 0.72), int(v * 0.45), 255)

        def grey(x, y):  # the same boards in grey: tints colour it
            v = planks(x, y)[0]
            return (v + 60, v + 60, v + 60, 255)

        def leaves(x, y):  # leaf blobs with holes: CUTOUT drops the clear texels
            d = ((x - 8) ** 2 + (y - 9) ** 2) ** 0.5
            hole = (x * 5 + y * 3) % 7 == 0 or d > 7.5
            return (40 + (x * 11) % 40, 120 + (y * 13) % 60, 40, 0 if hole else 255)

        def tiles(x, y):  # 8x8 floor tile
            return (200, 190, 170, 255) if (x < 7 and y < 7) else (90, 80, 70, 255)

        crate_tex = e.create_texture(16, 16, image(16, planks))
        grey_tex = e.create_texture(16, 16, image(16, grey))
        leaf_tex = e.create_texture(16, 16, image(16, leaves))
        tile_tex = e.create_texture(8, 8, image(8, tiles), wrap="repeat", mipmaps=True)  # no shimmer far away
        self.screen_tex = e.create_texture(32, 16, bytes(32 * 16 * 4))
        crate = e.create_mesh(kit.textured_box(1.4, 1.4, 1.4, e.create_material(M(color=T, texture=crate_tex))))
        tinted = e.create_mesh(kit.textured_box(1.0, 1.0, 1.0, e.create_material(M(color=T, texture=grey_tex))))
        leaf_mat = e.create_material(M(shading=ae.Shading.UNLIT, color=T, texture=leaf_tex, alpha_mode=ae.AlphaMode.CUTOUT,
                                       double_sided=True))
        card = e.create_mesh(kit.quad(1.8, 1.8, leaf_mat, centre=(0.0, 0.9, 0.0)))
        floor = e.create_mesh(kit.plane(5.0, 5.0, material=e.create_material(M(color=T, texture=tile_tex)), tiles=6))
        screen = e.create_mesh(kit.quad(2.4, 1.2, e.create_material(M(shading=ae.Shading.UNLIT, color=T, texture=self.screen_tex,
                                                                        double_sided=True))))
        x0 = -13.0
        w.spawn(floor, position=(x0 - 3.0, 0.02, -14.0))
        self.spinning.append((w.spawn(crate, position=(x0, 0.7, -14.0)), 0.3))
        for k, tint in enumerate((RED, GREEN)):
            self.spinning.append((w.spawn(tinted, position=(x0 - 2.2, 0.5 + 1.05 * k, -14.0), tint=tint), 0.2 - 0.4 * k))
        for k in range(3):  # three cards at 60 degrees: a bush from every side
            w.spawn(card, position=(x0 - 4.4, 0.0, -14.0), yaw=k * math.pi / 3)
        w.spawn(screen, position=(x0 - 6.6, 1.4, -14.0))
        self.labels.append(((x0 - 3.3, 3.0, -14.0), "TEXTURES: CRATE  TINT  CUTOUT  TILED  LIVE"))

    def sprites(self, e, w):
        """HD-2D sprites (docs/textures.md T3b, T3d): pixel art in the 3D world. assets/sprites.apak is one atlas built
        by `alia assets` from pipeline/coin/*.png (pipeline/coin.py draws the coin's spin, twelve 16x16 frames, and a
        spark). An arc of coins floats between the two rows: upright billboards (they turn to the camera, stay
        upright), each with its own Flipbook (Node.uv_rect: one instanced draw, a frame per coin). Sparks rise from
        them, particles as full billboards turning in the view's plane."""
        self.coins = []
        path = next((p for p in (os.path.join(HERE, "assets", "sprites.apak"), os.path.join(HERE, "..", "assets", "sprites.apak"))
                     if os.path.exists(p)), None)
        if path is None:  # run without the project's assets (the sandbox's file on its own)
            self.labels.append(((0.0, 1.9, -8.0), "SPRITES: NO ASSETS/SPRITES.APAK (ALIA ASSETS)"))
            return
        M, T = ae.Material, ae.ColorSource.TEXTURE
        tex = e.load_assets(path).textures["sprites"]
        cutout = dict(shading=ae.Shading.UNLIT, color=T, texture=tex, alpha_mode=ae.AlphaMode.CUTOUT)
        coin = e.create_mesh(kit.sprite(1.0, 1.0, e.create_material(M(**cutout)), pivot=(0.5, 0.5)))
        spark = e.create_mesh(kit.sprite(1.0, 1.0, e.create_material(M(**cutout, uv_rect=tex.regions["spark"])),
                                         pivot=(0.5, 0.5)))
        sparks = e.particles(spark, lifetime=(0.6, 1.2), speed=(0.1, 0.4), velocity=(0, 0.5, 0), size=(0.15, 0.25),
                             rotation=(0, 6.3), spin=(-2, 2), gravity=0.0, shape="sphere", radius=0.45,
                             size_over_life=[(0.0, 0.3), (0.3, 1.0), (1.0, 0.0)], billboard="full", max_particles=80)
        spin = kit.frames(tex.regions, "coin")
        for k in range(7):
            x = 4.5 - 1.5 * k
            node = w.spawn(coin, position=(x, 0.9, -8.0), billboard="upright")
            w.spawn_emitter(sparks, parent=node, rate=2.5, seed=3 + k)
            self.coins.append((node, kit.Flipbook(spin, fps=12, offset=k), x))
        self.labels.append(((0.0, 1.9, -8.0), "SPRITES: ATLAS  BILLBOARD  FLIPBOOK"))

    def imported(self, e, w):
        """An outside model (docs/import.md): the Khronos sample Lantern, a glTF as it came (pipeline/models/README.md).
        `alia assets` made assets/models.apak from it: its nodes a rig (post, chain, lantern), its 2048 JPEG texture
        scaled to 512 and ETC2-compressed. The lantern is put under the chain (set_parent, keep_world) and the chain
        swings about its top: two bones moved by game code. A soft ADD glow sits in the lantern."""
        self.lantern = None
        path = next((p for p in (os.path.join(HERE, "assets", "models.apak"), os.path.join(HERE, "..", "assets", "models.apak"))
                     if os.path.exists(p)), None)
        if path is None:
            self.labels.append(((17.5, 3.4, -14.0), "IMPORTED: NO ASSETS/MODELS.APAK (ALIA ASSETS)"))
            return
        rig = e.load_assets(path).rigs["lantern"]
        post = w.spawn_rig(rig, position=(17.5, 0.0, -14.0))
        chain, lamp = post.bone("LanternPole_Chain"), post.bone("LanternPole_Lantern")
        lamp.set_parent(chain, keep_world=True)          # the lantern hangs from the chain from now on
        glow = e.create_material(ae.Material(shading=ae.Shading.UNLIT, color=ae.ColorSource.TEXTURE,
                                             texture=kit.glow_texture(e), alpha_mode=ae.AlphaMode.ADD,
                                             depth_offset=0.3))  # in front of the lantern, not cut by it
        w.spawn(e.create_mesh(kit.sprite(0.7, 0.7, glow, pivot=(0.5, 0.5))), parent=lamp, billboard="full",
                tint=YELLOW)
        self.lantern = (chain, chain.position)
        self.labels.append(((17.5, 3.4, -14.0), "IMPORTED GLTF: RIG  MAX_SIZE  ETC2"))

    def update_imported(self):
        if self.lantern is None:
            return
        chain, pivot = self.lantern                       # the chain's middle; it swings about its top
        a = 0.3 * math.sin(self.t * 2.2)
        top = 0.065                                       # half the chain's length (0.13 m)
        chain.position = (pivot[0] + top * math.sin(a), pivot[1] + top - top * math.cos(a), pivot[2])
        chain.roll = a

    def update_rumble(self, e):
        """The motors (e.rumble_pattern with alia_kit's presets): L2 a hit, R2 a heartbeat that goes on until R2 again.
        A hit replaces the heartbeat for its quarter of a second, then the heartbeat comes back."""
        pressed = e.input.pressed
        if pressed & ae.L2:
            hit = kit.rumble_hit()
            e.rumble_pattern(hit)
            self.beating, self.hit_until = False, self.t + sum(ms for _, _, ms in hit) / 1000
        if pressed & ae.R2:
            self.heartbeat, self.beating = not self.heartbeat, False
            if not self.heartbeat and self.t >= self.hit_until:
                e.rumble(0, 0, 0)
        if self.heartbeat and not self.beating and self.t >= self.hit_until:
            e.rumble_pattern(kit.rumble_heartbeat(bpm=72), loop=True)
            self.beating = True

    def update_sprites(self, dt):
        for k, (node, book, x) in enumerate(self.coins):
            book.update(dt)
            book.apply(node)
            node.position = (x, 0.9 + 0.25 * math.sin(self.t * 2.0 + k * 0.7), -8.0)

    def motion(self, e, w):
        """The motion sensors (e.motion, docs/api.md §7) with alia_kit's Tilt and GyroAim: a tray left of the walker
        tilts the way the machine is held (from the pose at the start, or L3) and a ball rolls on it; R3 turns gyro
        aiming on the free camera on and off. Without sensors (a PC, headless) the tray stays level."""
        e.motion.enabled = True
        self.tilt = kit.Tilt(max_angle=0.35)
        self.gyro = kit.GyroAim(sensitivity=1.0)
        self.gyro_on = True
        self.tray = w.spawn(e.create_mesh(box(3.0, 0.12, 3.0, LIGHT)), position=(13.0, 1.0, -14.0))
        rim = e.create_mesh(box(3.0, 0.3, 0.12, DARK))
        for k in range(4):  # the rim, so the ball has something to bounce off
            a = k * math.pi / 2
            w.spawn(rim, parent=self.tray, position=(1.5 * math.sin(a), 0.15, 1.5 * math.cos(a)), yaw=a)
        bp, bi = sphere(6, 8)
        ball = e.create_mesh(mesh(bp, bi, tri_palette=[RED] * (len(bi) // 3)))
        self.marble = w.spawn(ball, parent=self.tray, position=(0.0, 0.27, 0.0), scale=0.2)
        self.marble_p, self.marble_v = [0.0, 0.0], [0.0, 0.0]  # on the tray: x, z
        self.labels.append(((13.0, 2.6, -14.0), "TILT TRAY (MOTION)"))

    def update_motion(self, e, dt):
        m = e.motion
        self.tilt.update(m)
        if e.input.pressed & ae.R3:
            self.gyro_on = not self.gyro_on
        if e.input.pressed & ae.L3:
            self.tilt.recenter()
            self.marble_p, self.marble_v = [0.0, 0.0], [0.0, 0.0]
        if self.gyro_on:
            dyaw, dpitch = self.gyro.update(m, up=self.tilt.up)
            cam = self.cam
            cam.yaw = kit.wrap_angle(cam.yaw + dyaw)
            cam.pitch = kit.clamp(cam.pitch + dpitch, -1.3, 1.3)
        # The tray copies the tilt: the machine's right side is screen-right (-X here), its far edge +Z; an object's
        # +pitch lowers its +Z end, +roll its -X side. Gravity in the tray's frame rolls the ball (5/7 g: rolling).
        p, r = self.tilt.pitch, self.tilt.roll
        self.tray.set_rotation(0.0, p, r)
        acc = (-math.cos(p) * math.sin(r) * 9.8 * 5 / 7, math.sin(p) * 9.8 * 5 / 7)
        for k in range(2):
            v = (self.marble_v[k] + acc[k] * dt) * (1 - 0.6 * dt)
            x = self.marble_p[k] + v * dt
            if abs(x) > 1.3:  # the rim: bounce
                x, v = math.copysign(1.3, x), -v * 0.5
            self.marble_p[k], self.marble_v[k] = x, v
        self.marble.position = (self.marble_p[0], 0.27, self.marble_p[1])

    def apply_look(self):
        name, colors = PALETTES[self.palette]
        self.e.set_palette(bytes(c for rgb in colors for c in rgb))
        f = self.e.frame
        f.sky_top, f.sky_horizon = SKIES[name]
        f.fog_color = SKIES[name][1]
        f.fog_near, f.fog_full = 32.0, 75.0

    # ---- logic: 60 Hz (--logic-hz) ----
    def fixed_update(self, e, dt):
        i, pressed = e.input, e.input.pressed
        self.t += dt
        if pressed & ae.NORTH:
            self.fog = not self.fog
        if pressed & ae.WEST:
            self.ground_fog = not self.ground_fog
        if pressed & ae.EAST:
            self.sun_turns = not self.sun_turns
        if pressed & ae.SOUTH:
            self.help = not self.help
        if pressed & ae.SELECT:
            self.flash = not self.flash
        if pressed & ae.START:
            self.palette = (self.palette + 1) % len(PALETTES)
            self.apply_look()
        cam = self.cam
        if pressed & ae.L3:
            cam.position, cam.yaw, cam.pitch = START
            cam.teleport()  # a jump: don't slide there
        dead = lambda v: 0.0 if abs(v) < 0.15 else v  # noqa: E731
        up = (1 if i.held & ae.R1 else 0) - (1 if i.held & ae.L1 else 0)
        self.fly.update((dead(i.lx), dead(i.ly)), (dead(i.rx), dead(i.ry)), up, dt, floor=0.3)  # alia_kit
        self.update_motion(e, dt)
        self.update_sprites(dt)
        self.update_imported()
        self.update_rumble(e)
        # Exhibits turn, the fading cube breathes, the hierarchy spins: all world nodes, interpolated.
        for node, speed in self.spinning:
            node.yaw = self.t * speed
        self.fading.fade = 0.5 + 0.5 * math.sin(self.t * 1.5)
        self.base.yaw = self.t * 0.4
        # The walker goes round a circle of 2.5 m, facing along it; footfalls leave fading prints.
        a = self.t * 0.35
        self.walker.position = (6.0 + 2.5 * math.cos(a), 0.0, -14.0 + 2.5 * math.sin(a))
        self.walker.yaw = -a  # tangent to the circle
        self.ball.position = (-0.55 + 0.15 * math.sin(self.t * 0.9), 1.6 + 0.25 * math.sin(self.t * 1.7), 0.45)
        self.reach.weight = 0.5 + 0.5 * math.sin(self.t * 0.6)
        if self.t >= self.next_burst:  # the debris, in the next palette colour each time
            self.burst_tint = self.burst_tint % 6 + 1
            self.debris.burst(30, tint=self.burst_tint)
            self.next_burst = self.t + 1.5
        for event in self.walker.animator.fired:
            x, y, z = self.walker.attach_point(event["foot"]).world_position
            self.prints.append([self.e.world.spawn(self.footprint, position=(x, 0.0, z), yaw=-a), 0.0])
        for p in self.prints:
            p[1] += dt
            p[0].fade = min(1.0, p[1] / 2.0)
        # Collision: a ray from the camera through the crosshair.
        cy, sy, cp, sp = math.cos(cam.yaw), math.sin(cam.yaw), math.cos(cam.pitch), math.sin(cam.pitch)
        ray = (sy * cp, sp, cy * cp)
        hit = self.e.world.ray_cast(cam.position, ray, 80.0)
        if hit:
            self.aim = (f"{self.names.get(hit.user, '?')}  {hit.distance:.1f} M", hit.point)
        else:
            t = self.e.world.ray_ground(cam.position, ray, 80.0)
            self.aim = (f"GROUND  {t:.1f} M", tuple(p + d * t for p, d in zip(cam.position, ray))) if t else None
        for node, age in [p for p in self.prints if p[1] >= 2.0]:
            node.destroy()
        self.prints = [p for p in self.prints if p[1] < 2.0]
        for pivot, side in self.arms:
            lift = 0.25 * (1 - math.cos(self.t * 2 + side))  # 0..0.5 rad up from level: clear of the base
            pivot.set_rotation(self.t * 1.3 * side, 0.0, lift * side)  # the -X arm lifts with a negative roll
        # A material changed while meshes use it: the emissive sphere breathes.
        self.glow.emissive = 0.5 + 0.5 * math.sin(self.t * 2.0)
        e.update_material(self.mat["glow"], self.glow)

    # ---- drawing: every displayed frame ----
    def render(self, e, alpha):
        f, t = e.frame, self.t
        # the screen's texture: moving bars, drawn on the CPU and uploaded every frame
        k = int(t * 12)
        self.screen_tex.update(bytes(b for y in range(16) for x in range(32)
                                     for b in ((40, 220, 255, 255) if (x + y + k) % 8 < 3 else (10, 30, 60, 255))))
        f.fog_steps = 16 if self.fog else 0
        f.ground_fog, f.ground_top, f.ground_ramp = (0.8 if self.ground_fog else 0.0), 1.5, 45.0
        sun_yaw = t * 0.6 if self.sun_turns else 0.8
        f.sun.travel = (-math.cos(0.9) * math.sin(sun_yaw), -math.sin(0.9), -math.cos(0.9) * math.cos(sun_yaw))
        f.sun.ambient, f.sun.diffuse = 0.45, 0.65
        f.character.travel, f.character.ambient, f.character.diffuse = (0.6, -0.5, 0.6), 0.3, 0.9
        f.overlay = 0xC0202050 if self.flash else 0
        # Far out, where everything else is already lost in the fog: a beacon that ignores it, drawn
        # through draw() each frame (not a world node, not interpolated).
        e.draw(self.beacon, at(0.0, 5.0, 60.0, 2.0, yaw=t))
        labels = []
        for where, *rest in self.labels:
            if isinstance(where, ae.Node):  # follows a node
                x, y, z = where.world_position
                labels.append(((x, y + rest[0], z), rest[1]))
            else:
                labels.append((where, rest[0]))
        self.hud(e, labels, alpha)

    def hud(self, e, labels, alpha):
        w, h = e.scene_size
        for p, text in labels:
            if not text:
                continue
            s = kit.world_to_screen(e, p)
            if s and 0 <= s[0] < w and 0 <= s[1] < h:
                e.hud_text(s[0] - len(text) * 3, s[1], text, WHITE, 1, SHADOW)
        st = e.stats
        fps = 1000 / st["frame_ms"] if st["frame_ms"] > 0 else 0
        e.hud_rect(0, 0, w, 12, 0x00000080)
        e.hud_text(4, 3, f"{fps:5.1f} FPS  DRAWS {st['draws']:3d}  TRIS {st['triangles']:5d}  "
                   f"INST {st['instances']:3d}  CULLED {st['culled']:3d}  SUBMIT {st['submit_ms']:4.1f} MS  "
                   f"LOGIC {self.logic_hz:g} HZ  ALPHA {alpha:.2f}", WHITE, 1)
        # The crosshair and what it hits (the collision queries).
        e.hud_rect(w / 2 - 6, h / 2, 12, 1, WHITE)
        e.hud_rect(w / 2, h / 2 - 6, 1, 12, WHITE)
        if self.aim:
            text, point = self.aim
            s = kit.world_to_screen(e, point)
            if s:
                e.hud_rect(s[0] - 2, s[1] - 2, 5, 5, 0xFF4040FF)
            e.hud_text(w / 2 + 10, h / 2 + 6, text, WHITE, 1, SHADOW)
        if not self.help:
            return
        on = lambda b: "ON " if b else "OFF"  # noqa: E731
        lines = [f"X FOG {on(self.fog)}   Y GROUND FOG {on(self.ground_fog)}   A SUN TURNS {on(self.sun_turns)}",
                 f"START PALETTE {PALETTES[self.palette][0]}   SELECT FLASH {on(self.flash)}   B HELP   L3 RESET",
                 self.sticks_line(e), self.motion_line(e), self.rumble_line(e)]
        e.hud_rect(0, h - 12 * len(lines) - 6, w, 12 * len(lines) + 6, 0x00000080)
        for k, line in enumerate(lines):
            e.hud_text(4, h - 12 * (len(lines) - k) - 1, line, DIM, 1)


    def sticks_line(self, e):
        """The sticks' raw values (no dead zone; +y is down). Checking the sticks themselves is the system's
        (Settings, Controllers)."""
        i = e.input
        pad = "" if i.gamepad else "   NO GAMEPAD"
        return f"L STICK MOVE {i.lx:+.2f} {i.ly:+.2f}   R STICK LOOK {i.rx:+.2f} {i.ry:+.2f}   L1 / R1 DOWN / UP{pad}"

    def rumble_line(self, e):
        low, high = e.rumbling
        motors = f"MOTORS {low:.2f} {high:.2f}" if e.can_rumble else "NO MOTORS"
        return f"L2 RUMBLE HIT   R2 HEARTBEAT {'ON ' if self.heartbeat else 'OFF'}   {motors}"

    def motion_line(self, e):
        if not e.motion.available:
            return "R3 GYRO AIM   NO MOTION SENSORS: THE TRAY STAYS LEVEL"
        on = "ON " if self.gyro_on else "OFF"
        return (f"R3 GYRO AIM {on}   TILT ROLL {math.degrees(self.tilt.roll):+5.1f}  "
                f"PITCH {math.degrees(self.tilt.pitch):+5.1f}   L3 LEVEL")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--logic-hz", type=float, default=60.0, help="logic steps per second (10 shows interpolation)")
    args = parser.parse_args(ae.strip_runtime_flags(sys.argv[1:]))
    ae.run(Sandbox(args.logic_hz), argv=sys.argv[1:], title="alia-engine sandbox", fixed_hz=args.logic_hz,
           app_id="pad.alia.engine.sandbox")


if __name__ == "__main__":
    main()
