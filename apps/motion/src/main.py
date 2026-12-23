"""alia-engine motion sensor test: e.motion's readings (accelerometer, gyroscope), a spirit level from gravity's
direction, the angles turned about each axis (integrated from motion.turn) and the sample rate. For checking the
sensors: axis directions, scale (|a| lying still should be 1 g), gyro bias (still: 0 deg/s, the angles don't drift).
Run from apps/motion/ (docs/project.md):

    alia run                                     PC window (no sensors: says so)
    alia cart && alia install                    as a cart on the handheld

Axes are the gamepad's: +x right, +y out of the screen's face, +z towards the player.
Controls: START zeroes the turned angles; SELECT pauses the trace.
"""

import math
import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "python"))  # the cart's engine

import alia_engine as ae  # noqa: E402

G = 9.80665
WHITE, DIM, GRID, BG, SHADOW = 0xFFFFFFFF, 0x8090A0FF, 0x405060FF, 0x101820FF, 0x000000C0
AXES = (("X", 0xFF6060FF), ("Y", 0x60E060FF), ("Z", 0x60A0FFFF))
TRACE = 200  # steps of history in the traces


class Game:
    def init(self, e):
        e.frame.sky_top = e.frame.sky_horizon = 0x080C10
        e.motion.enabled = True
        self.angles = [0.0, 0.0, 0.0]  # degrees turned about x, y, z since START
        self.accel_trace = deque(maxlen=TRACE)
        self.gyro_trace = deque(maxlen=TRACE)
        self.paused = False
        self.rate, self.count, self.clock = 0.0, 0, 0.0

    def fixed_update(self, e, dt):
        m, i = e.motion, e.input
        if i.pressed & ae.START:
            self.angles = [0.0, 0.0, 0.0]
        if i.pressed & ae.SELECT:
            self.paused = not self.paused
        for k in range(3):
            self.angles[k] += math.degrees(m.turn[k])
        self.count += len(m.samples())
        self.clock += dt
        if self.clock >= 1.0:  # samples per second, over the last second
            self.rate, self.count, self.clock = self.count / self.clock, 0, 0.0
        if not self.paused:
            self.accel_trace.append(m.accel)
            self.gyro_trace.append(m.gyro)

    def trace(self, e, x, y, w, h, values, scale, title):
        e.hud_rect(x, y, w, h, BG)
        e.hud_rect(x, y + h // 2, w, 1, GRID)
        e.hud_text(x + 2, y + 2, title, DIM, 1)
        for n, v in enumerate(values):
            px = x + w - len(values) + n
            for k, (_, colour) in enumerate(AXES):
                py = y + h / 2 - max(-1.0, min(1.0, v[k] / scale)) * (h / 2 - 1)
                e.hud_rect(px, py, 1, 1, colour)

    def level(self, e, cx, cy, r, a):
        """A spirit level for the machine lying screen up: the bubble floats to the high side."""
        e.hud_rect(cx - r, cy - r, 2 * r, 2 * r, BG)
        e.hud_rect(cx - r, cy, 2 * r, 1, GRID)
        e.hud_rect(cx, cy - r, 1, 2 * r, GRID)
        n = math.sqrt(a[0] ** 2 + a[1] ** 2 + a[2] ** 2)
        if n > 1e-3:
            # accel is the reaction to gravity (it points up): a side that dips gets a negative share of it, and the
            # bubble goes the other way, to the high side. Lying flat (all of it on y) the bubble is centred.
            bx, bz = a[0] / n, a[2] / n
            e.hud_rect(cx + bx * r - 4, cy + bz * r - 4, 9, 9, WHITE)
        e.hud_text(cx - r, cy - r - 12, "LEVEL (FLAT)", DIM, 1)

    def render(self, e, alpha):
        m = e.motion
        w, h = e.scene_size
        x0 = 8
        if not m.available:
            e.hud_text(x0, 8, "NO MOTION SENSORS", WHITE, 2, SHADOW)
            e.hud_text(x0, 28, "a PC, or a simulator without them: every reading is 0", DIM, 1)
        else:
            e.hud_text(x0, 8, f"MOTION  {self.rate:5.1f} samples/s", WHITE, 1, SHADOW)
        a, g = m.accel, m.gyro
        mag = math.sqrt(a[0] ** 2 + a[1] ** 2 + a[2] ** 2) / G
        y = 44
        for k, (name, colour) in enumerate(AXES):
            e.hud_text(x0, y + 12 * k,
                       f"{name}  a {a[k] / G:+.3f} g   w {math.degrees(g[k]):+8.2f} deg/s   turned {self.angles[k]:+8.1f} deg",
                       colour, 1, SHADOW)
        e.hud_text(x0, y + 40, f"|a| {mag:.3f} g", WHITE, 1, SHADOW)
        self.trace(e, x0, 112, 300, 90, self.accel_trace, 2 * G, "ACCEL  +-2 g")
        self.trace(e, x0, 210, 300, 90, self.gyro_trace, math.radians(360), "GYRO  +-360 deg/s")
        self.level(e, w - 110, 160, 90, a)
        state = "PAUSED" if self.paused else "LIVE"
        e.hud_text(x0, h - 12, f"{state}   START: zero the angles   SELECT: pause the traces   "
                   "+x right, +y out of the screen, +z to you", DIM, 1)


if __name__ == "__main__":
    ae.run(Game(), argv=sys.argv[1:], title="alia-engine motion test", app_id="pad.alia.engine.motion")
