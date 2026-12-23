# Baked formats

What the engine reads at run time. Everything is baked on the PC (architecture §1: no asset import on the
device) and shipped inside the cart. Little-endian throughout; the board (aarch64) and the PC are both
little-endian, so arrays are read as they are.

## Resource pack `.apak`, version 1 (2026-10-29)

Written by `tools/alia_pack.py` (pure Python), read by `src/asset/pack.cpp`; in a game:
`assets = engine.load_assets("gen/meshes.apak")` gives everything by name (`.meshes`, `.materials`, `.textures`,
`.rigs`); `meshes, materials = engine.load_pack(...)` (or `engine.load_meshes(...)` for the meshes) gives `{name: id}`. Relative paths are taken from the cart's
`content/` (`$ALIA_CART_DIR/content`), or from the working directory when there is no cart.

```
header (16 B)   "APAK"  u16 version = 1  u16 0  u32 entry count  u32 directory offset
entries         each starts on a 4-byte boundary
directory       per entry: u8 type  u8 flags (0)  u16 name length  u32 offset  u32 size  name (UTF-8)
```

Names are unique per type. The writer sorts entries by (type, name), so the same input gives the same bytes
(generated files can be checked in and compared with `--check`). Readers ignore entry types they don't know,
so a newer pack with extra types still loads in an older engine; a change to an existing type's layout bumps
the version.

### Type 1: mesh

```
u32 vertex count (1..65535)  u32 triangle count  u8 colours  u8 flags  u16 0
f32 positions[vertices][3]          metres
u16 indices[triangles][3]           counter-clockwise front faces
colours bit 0: u8 palette index[triangles]
colours bit 1: u8 rgb[vertices][3]                   (after the palette indices when both are there)
flags bit 0: double-sided (every part, whatever its material says)
flags bit 1: a part table follows:
    u32 count (>= 1), then per part: u32 first triangle  u32 triangle count  u16 name length  material name
    (an empty name is the default material)
flags bit 2: f32 uv[vertices][2] last, after the part table   u, v for textured materials; 0, 0 the image's top-left
```

The UVs come last (added 2026-11-04, docs/textures.md T2) so an engine from before them still reads the rest of the
mesh and ignores them; a pack whose materials are textured needs an engine that has textures anyway.

Without a part table the mesh is one part with the **default material**, which picks from the colours the mesh has:
palette indices → flat shaded, palette colours; otherwise vertex RGB → smooth shaded (normals averaged from the
faces). The colour values 1 and 2 of the first version of this table mean the same as before, so older packs read
unchanged. Normals are not stored: the engine derives them from the part's shading when it builds the GPU buffers.

### Type 2: material (docs/api.md §2)

```
u8 shading (0 flat, 1 smooth, 2 unlit)  u8 colour (0 palette, 1 vertex, 2 texture)  u8 palette index (0..31; see flags bit 3)  u8 light (0 sun, 1 character)
f32 ambient  f32 diffuse        negative: the light's own values
f32 emissive                    0..1
u8 alpha mode (0 opaque, 1 blend, 2 cutout, 3 add)  u8 flags (bit 0 double-sided, bit 1 fog, bit 2 ground fog, bit 3 palette index 0 is black)  u16 0
f32 opacity                     0..1, blend only
str texture                     u16 length + UTF-8: a texture entry of the same pack ("" none)
f32 uv_rect[4]                  u0, v0, u1, v1: the part of the texture the mesh's uv 0..1 cover
f32 depth_offset                m towards the eye (>= 0; added 2026-12-23: an older material ends before it, 0)
```

The palette index: 1..31 the whole part in that colour; 0 is black with flags bit 3 and "the mesh's own colours"
without it (the writer stores "none" as 0 without the bit, so every pack from before the bit, 2026-12-23, reads as
it did, and an older engine reads a black material as "the mesh's own colours").

The texture name and `uv_rect` were added on 2026-11-04 (docs/textures.md T3a) after the first version's fields, so
an engine from before them reads the rest and stops there; a material without them (an older pack) has no texture
(magenta until the game sets one) and the whole texture as its `uv_rect`. A material naming a texture the pack
doesn't have draws magenta, with a warning in the log (the writer refuses it). Meshes name materials of the same
pack. The engine loads the textures first, then every material, then the meshes; a part naming a material the
pack doesn't have is an error (the writer checks it too). On an error nothing of the pack is left loaded.

### Type 3: rig (docs/api.md §4)

```
str = u16 length + UTF-8 bytes
collider = u8 shape (0 none, 1 sphere, 2 capsule)  f32 a[3]  f32 b[3]  f32 r  u32 layers  u32 user  i8 priority  (38 B)
u16 bones; per bone:  str name  i16 parent (an earlier bone, -1 for the root)  f32 offset[3]  str mesh ("" none)
                      u8 n; n x collider (in the bone's frame)
u16 slots; per slot:  u16 bone  f32 offset[3]  f32 rot[3] (degrees)  u8 variants  str mesh[variants] ("" = empty)
                      collider (in the slot's frame; shape 0: none)
u16 attach; per point: str name  u16 bone  f32 offset[3]
u16 anims; per anim:  str name  u8 loop  u16 keys  u8 has_root_y  [f32 root_y[keys]]
                      u16 tracks; per track: u16 bone  f32 angles[keys][3] (degrees, Ry * Rx * Rz)
                      u16 events; per event: u8 phase  str type
                                             u8 n; n x (str key, str value)
                                             u8 n; n x (str key, f32 value)
```

Meshes are named, not stored: the engine resolves them against the meshes loaded from packs when a rig is spawned.
`tools/alia_pack.py` `add_rig()` takes the shape of Megalith's `assets/rigs/*.json` (colliders as `{"type", "c" or "a"/"b",
"r", "layers", "user", "priority"}`); keys the engine doesn't use (hp, tags, hookable) are left out.

### Type 4: texture (docs/textures.md §4)

```
u16 width  u16 height           from the image's header (the writer reads it)
u8 format                       0: a PNG or JPEG file as it was given, decoded when the pack is loaded;
                                1: ETC2 RGB, 2: ETC2 RGBA (EAC alpha), uploaded as they are (docs/textures.md T3c)
u8 flags                        bit 0 linear filter (else nearest), bit 1 repeat (else clamp), bit 2 mipmaps,
                                bit 3 an atlas: a region table follows the file's bytes
u16 0
u32 size, then the file's bytes (format 0) or the levels (1, 2):
                                u8 levels (1, or with flags bit 2 a full chain down to 1x1); per level u32 size and
                                its 4x4 blocks, 8 bytes (RGB) or 16 (RGBA) each, ceil(w/4) x ceil(h/4) of them,
                                bottom block row first (GL's order); level i is max(1, w >> i) x max(1, h >> i)
flags bit 3: u16 regions; per region: u16 name length  name (UTF-8, no '/')  u16 x  u16 y  u16 w  u16 h
                                      (pixels of the stored image, top-left origin)
```

The region table (added 2026-12-22, docs/textures.md T3b) comes after the image, so an engine from before it reads the
texture and ignores the table. A material never names a region in the pack: the writer turns `texture="ui/heart"` into
the atlas `ui` with the region in its `uv_rect`; the regions are there for the game (`Texture.regions`).

Bigger than 2048 on the longer side is scaled down when loaded. The textures of a pack are decoded on several
threads. Still to come in this entry: ETC2 (a new format value, docs/textures.md T3c).

**Not quantized yet.** The architecture (§1, §3) plans 16–24-byte vertices for the board's memory bandwidth.
The E2 budget (§6.2) shows no game needs it yet (Megalith draws about a thousand triangles), and float positions
keep pictures identical to the source. When a game's vertex bandwidth shows up in `alia-bench`, a mesh entry
with int16 positions (per-mesh scale and offset) and packed normals becomes a new colour/position mode, with the
GPU vertex format to match.

ETC2 (formats 1 and 2, added 2026-12-23) is at most 2048 on each side; an engine from before it refuses such a texture.
