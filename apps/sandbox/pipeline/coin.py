"""Draws the sandbox's sprite art: a spinning coin, 12 frames of 16x16 pixels (coin/coin0.png ... coin11.png), and a
5x5 sparkle (coin/spark.png). Plain Python, no dependencies; run it when the art changes, then `alia assets` packs
the frames into one atlas (alia.toml: atlas = { sprites = ["pipeline/coin/*.png"] }):

    python3 pipeline/coin.py && alia assets

The coin turns about its vertical axis: its face is an ellipse that narrows with cos(angle), the rim shows on one
side while it turns and becomes a bar when it's edge-on. A 1-pixel dark outline, light from the top left.
"""

import math
import os
import struct
import zlib

N, SIZE, R = 12, 16, 7.0  # frames, pixels, radius
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "coin")
CLEAR = (0, 0, 0, 0)
OUTLINE = (92, 48, 12, 255)
RIM = (176, 104, 24, 255)
RIM_LIGHT = (214, 142, 40, 255)
BODY = (242, 182, 44, 255)
SHADE = (204, 136, 28, 255)
LIGHT = (255, 224, 112, 255)
SHINE = (255, 250, 214, 255)


def png(w, h, pixels):
    raw = b"".join(b"\0" + bytes(c for p in pixels[y * w:(y + 1) * w] for c in p) for y in range(h))

    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body) & 0xFFFFFFFF)

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def face():
    """The coin seen face-on, 14x14 (None outside): an embossed ring, a raised mark, light from the top left."""
    grid = []
    for y in range(14):
        row = []
        for x in range(14):
            px, py = x - 6.5, y - 6.5
            d = math.hypot(px, py) / 7.0
            if d > 1.0:
                row.append(None)
            elif 0.56 <= d <= 0.72:
                row.append(LIGHT if px + py < -1 else SHADE)        # the ring: lit above-left, in shadow below-right
            elif d < 0.56:
                if abs(py) <= 2.5 and x == 6:
                    row.append(LIGHT)                                # the mark: a raised bar ...
                elif abs(py) <= 2.5 and x == 7:
                    row.append(SHADE)                                # ... and its shadow
                else:
                    row.append(BODY)
            elif px + py < -4:
                row.append(SHINE if (x, y) in ((2, 4), (3, 3), (4, 2)) else LIGHT)
            elif px + py > 4:
                row.append(SHADE)
            else:
                row.append(BODY)
        grid.append(row)
    return grid


FACE = face()


def coin(k):
    a = math.cos(2 * math.pi * k / N)
    s = math.sin(2 * math.pi * k / N)
    half = max(R * abs(a), 0.7)        # the face's half width
    thick = 2.6 * abs(s)               # how much rim shows
    side = 1.0 if s >= 0 else -1.0     # which side the rim is on
    face_x = -side * thick / 2         # the face moves away from the rim

    def in_face(x, y):
        return ((x - face_x) / half) ** 2 + (y / R) ** 2 <= 1.0

    def in_coin(x, y):  # the face swept across the coin's thickness
        steps = 8
        return any(((x - (face_x + side * thick * i / steps)) / half) ** 2 + (y / R) ** 2 <= 1.0 for i in range(steps + 1))

    shape = [[in_coin(x + 0.5 - SIZE / 2, y + 0.5 - SIZE / 2) for x in range(SIZE)] for y in range(SIZE)]
    pixels = []
    for y in range(SIZE):
        for x in range(SIZE):
            if not shape[y][x]:
                pixels.append(CLEAR)
                continue
            edge = any(not (0 <= x + dx < SIZE and 0 <= y + dy < SIZE and shape[y + dy][x + dx])
                       for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)))
            px, py = x + 0.5 - SIZE / 2, y + 0.5 - SIZE / 2
            if edge:
                pixels.append(OUTLINE)
            elif not in_face(px, py):
                pixels.append(RIM_LIGHT if py < -3 else RIM)
            else:
                tx = min(13, max(0, int((px - face_x) / half * 7.0 + 7.0)))  # the face squeezed to its width
                ty = min(13, max(0, y - 1))
                pixels.append(FACE[ty][tx] or BODY)
    return pixels


def spark():
    o, c = SHINE, LIGHT
    _ = CLEAR
    rows = [[_, _, c, _, _],
            [_, c, o, c, _],
            [c, o, o, o, c],
            [_, c, o, c, _],
            [_, _, c, _, _]]
    return [p for row in rows for p in row]


def main():
    os.makedirs(OUT, exist_ok=True)
    for k in range(N):
        with open(os.path.join(OUT, f"coin{k}.png"), "wb") as f:
            f.write(png(SIZE, SIZE, coin(k)))
    with open(os.path.join(OUT, "spark.png"), "wb") as f:
        f.write(png(5, 5, spark()))
    print(f"{N} coin frames and a spark in {OUT}")


if __name__ == "__main__":
    main()
