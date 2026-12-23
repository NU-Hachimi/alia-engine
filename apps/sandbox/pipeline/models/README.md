# Outside models

`lantern.glb`: the **Lantern** of the Khronos glTF sample assets
(github.com/KhronosGroup/glTF-Sample-Assets, Models/Lantern), CC0-1.0, exactly as downloaded. Its four 2048×2048 PNG
maps are base colour, metal/roughness, normal and emissive. The importer keeps the base colour, with the emissive map
added into it (the glass glows; the engine has no emissive maps). It drops the rest, which the engine's per-vertex
shading has no use for (docs/import.md §2). The source
keeps them all, so a later engine that draws them can import them again.

`alia assets` (alia.toml) imports it:
- **scale 0.1**: the file is in decimetres, 25.7 high, so the post comes out 2.6 m.
- **rig "lantern"**: its four nodes become bones.
- **max_size 512**: the texture is scaled down.
- **compress "etc2"**: the texture is stored ETC2-compressed (175 KB on the GPU, against 21 MB for the 2048 RGBA8).
