"""alia-engine camera test (docs/camera.md): the camera's image behind a 3D scene, a viewfinder box, a photo mode,
and the camera's state, mode and frame rate. Run from apps/camera/ (docs/project.md):

    alia cart && alia install                    as a cart on the board (the camera needs the handheld)
    alia run                                     on the PC: no camera service there yet ("unavailable")

Screenshots are the system's (its screenshot key puts what is on the screen into the system album). The photo mode
is the game's own, as in other games: entering it changes nothing on the screen and the game goes on (or holds
still: a setting), its settings (hide the HUD, hide the objects, still / moving) show on the screen as they are
changed, the shutter takes exactly what is on the screen (without the photo mode's own panel), and leaving puts
everything back as it was. Photos go into the
cart's saves as photo-N.png (the system's "save to album" isn't there yet) and the album here shows them.

Controls:
    Y (west)       photo mode
      L1             HUD shown / hidden
      R1             objects shown / hidden
      X (north)      the game moving / still
      A (east)       the shutter
      B (south)      back (the settings end with the photo mode)
    A (east)       the cube's material: orange / black / glass / half see-through / additive
    B (south)      background: cover / fit / off (with off, a viewfinder box instead)
    START          close the camera / open it again
    X (north)      the album: the photos (src/album.py)
    left stick     turn the cube
"""

import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "python"))  # the cart's engine

import alia_engine as ae  # noqa: E402
import alia_kit as kit  # noqa: E402
from album import Album  # noqa: E402

WHITE, DIM, SHADOW = 0xFFFFFFFF, 0xC0C8D0FF, 0x000000C0
BACKGROUNDS = ("cover", "fit", "off")
FLASH = 0.12  # s of white after the shutter
# the cube's looks: (name, Material fields). The blended ones are drawn after the opaque ones, over the camera image
LOOKS = (
    ("ORANGE", dict(palette_index=kit.pal.ORANGE)),
    ("BLACK", dict(palette_index=kit.pal.BLACK)),
    ("GLASS", dict(palette_index=kit.pal.SKY, alpha_mode=ae.AlphaMode.BLEND, opacity=0.3)),
    ("HALF", dict(palette_index=kit.pal.ORANGE, alpha_mode=ae.AlphaMode.BLEND, opacity=0.6)),
    ("ADDITIVE", dict(palette_index=kit.pal.ORANGE, alpha_mode=ae.AlphaMode.ADD, opacity=0.8)),
)


class PhotoMode:
    """The photo mode's settings. A fresh one each time the mode is entered: nothing carries over."""

    def __init__(self):
        self.hud = True       # the game's HUD shown
        self.objects = True   # the 3D objects shown
        self.moving = True    # the game goes on (False: it holds still)
        self.shutter = 0      # 1: asked for, the next frame is drawn without the panel; 2: that frame is on the screen
        self.flash_until = 0.0


class Game:
    def init(self, e):
        # one mesh per look (palette_index is baked into the mesh), the cube's mesh swapped
        # (the colour given to the box too: a material's palette_index 0, black, means "the mesh's colours")
        self.looks = [e.create_mesh(kit.box(1.2, 1.2, 1.2, m["palette_index"], material=e.create_material(ae.Material(**m))))
                      for _, m in LOOKS]
        self.look = 0
        self.cube = e.world.spawn(self.looks[0], position=(0, 2, 5))
        e.world.camera.position, e.world.camera.yaw = (0, 2, 0), 0.0
        self.background = 0
        # carry on after what's saved already (a relaunch must not write over photo-1)
        nums = [int(n[6:].split(".")[0]) for n in ae.save.names() if n.startswith("photo-") and n[6:].split(".")[0].isdigit()]
        self.photos, self.note = max(nums, default=0), ""
        self.photo = None  # PhotoMode while in it
        self.album = None
        self.rate, self.last_seq, self.last_t = 0.0, None, time.monotonic()
        e.lens.open()

    def fixed_update(self, e, dt):
        i = e.input
        if self.album:
            if not self.album.step(i):
                self.album = None
            return
        if self.photo:
            self.photo_step(i)
            if self.photo and self.photo.moving:
                self.tick(i, dt)
        else:
            self.play_step(e, i, dt)
            self.tick(i, dt)
        self.cube.visible = self.photo is None or self.photo.objects
        e.frame.lens_background = BACKGROUNDS[self.background]
        # the camera's frame rate, from its sequence numbers
        cam, now = e.lens, time.monotonic()
        if now - self.last_t >= 1.0:
            seq = cam.frame.sequence if cam.frame else None
            if seq is not None and self.last_seq is not None:
                self.rate = (seq - self.last_seq) / (now - self.last_t)
            self.last_seq, self.last_t = seq, now

    def play_step(self, e, i, dt):
        if i.pressed & ae.NORTH:
            self.album = Album(e)
            return
        if i.pressed & ae.WEST:
            self.photo, self.note = PhotoMode(), ""
            return
        if i.pressed & ae.EAST:
            self.look = (self.look + 1) % len(LOOKS)
            self.cube.mesh = self.looks[self.look]
        if i.pressed & ae.SOUTH:
            self.background = (self.background + 1) % len(BACKGROUNDS)
        if i.pressed & ae.START:
            if e.lens.state == "closed":
                e.lens.open()
            else:
                e.lens.close()

    def tick(self, i, dt):
        """The game: the cube turns (the left stick turns it more)."""
        self.cube.yaw += (0.6 + i.lx * 3) * dt
        self.cube.pitch += i.ly * 3 * dt

    def photo_step(self, i):
        p = self.photo
        if p.shutter:
            return  # the shot is being taken
        if i.pressed & ae.SOUTH:
            self.photo = None  # back: the settings go with it
            return
        if i.pressed & ae.L1:
            p.hud = not p.hud
        if i.pressed & ae.R1:
            p.objects = not p.objects
        if i.pressed & ae.NORTH:
            p.moving = not p.moving
        if i.pressed & ae.EAST:
            p.shutter = 1

    def render(self, e, alpha):
        if self.album:
            self.album.update()
            self.album.render()
            return
        p = self.photo
        if p and p.shutter == 2:
            self.take(e)  # the last frame shown: the scene without the panel
        if p is None or p.hud:
            self.hud(e)
        if p:
            self.panel(e)

    def take(self, e):
        """What is on the screen now (the scene target: 640x360, the HUD in it) into the saves."""
        p = self.photo
        p.shutter, p.flash_until = 0, time.monotonic() + FLASH
        name = f"photo-{self.photos + 1}.png"
        path = os.path.join(tempfile.gettempdir(), name)
        try:
            e.screenshot(path, scene_only=True)
            with open(path, "rb") as f:
                data = f.read()
            os.remove(path)
            ae.save.write(name, data)
            self.photos += 1
            self.note = f"saved {name} ({len(data) // 1024} KiB)"
        except OSError as err:  # ENOSPC: the cart's save quota ([save] quota_kb) is full
            self.note = f"not saved: {err.strerror or err}. X: the album, Y twice there deletes"
        except RuntimeError as err:
            self.note = f"photo failed: {err}"

    def hud(self, e):
        """The game's HUD: what the photo mode's L1 hides."""
        cam = e.lens
        w, h = e.scene_size
        if BACKGROUNDS[self.background] == "off":
            e.hud_lens(w - 170, 30, 160, 120)
            e.hud_rect(w - 171, 29, 162, 1, WHITE); e.hud_rect(w - 171, 150, 162, 1, WHITE)
            e.hud_rect(w - 171, 29, 1, 122, WHITE); e.hud_rect(w - 10, 29, 1, 122, WHITE)
        e.hud_rect(0, 0, w, 24, 0x00000090)
        m = cam.mode
        mode = f"{m.width}x{m.height} {m.order} turn {m.turn}" if m else "-"
        size = "%dx%d" % cam.size if cam.size else "-"
        e.hud_text(4, 3, f"CAMERA {cam.state.upper()}  MODE {mode}  IMAGE {size}  {self.rate:4.1f} FPS  "
                         f"{'ZERO COPY' if cam.zero_copy else 'COPIED'}", WHITE, 1, SHADOW)
        e.hud_text(4, 13, cam.message or f"background {BACKGROUNDS[self.background]}", DIM, 1)
        e.hud_text(4, h - 22, self.note, WHITE, 1, SHADOW)
        e.hud_text(4, h - 11, f"Y: PHOTO MODE  A: MATERIAL {LOOKS[self.look][0]}  B: BACKGROUND  X: ALBUM  START: CAMERA", DIM, 1, SHADOW)

    def panel(self, e):
        """The photo mode's own panel: never in a photo (the frame after the shutter is drawn without it)."""
        p = self.photo
        w, h = e.scene_size
        if p.shutter == 1:
            p.shutter = 2  # this frame goes to the screen clean; the next render takes it
            return
        if time.monotonic() < p.flash_until:
            e.hud_rect(0, 0, w, h, 0xFFFFFFA0)
        on = lambda b: "SHOWN " if b else "HIDDEN"  # noqa: E731
        x, y = w / 2 - 150, h - 72  # above the game's bottom lines
        e.hud_rect(x, y, 300, 34, 0x000000B0)
        e.hud_text(x + 8, y + 4, "PHOTO MODE", WHITE, 1, SHADOW)
        e.hud_text(x + 8, y + 15, f"L1 HUD {on(p.hud)}  R1 OBJECTS {on(p.objects)}  X {'MOVING' if p.moving else 'STILL'}",
                   DIM, 1, SHADOW)
        e.hud_text(x + 8, y + 26, "A: SHUTTER   B: BACK", DIM, 1, SHADOW)


if __name__ == "__main__":
    ae.run(Game(), argv=sys.argv[1:], title="alia-engine camera test", app_id="pad.alia.engine.camera")
