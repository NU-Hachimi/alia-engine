// ETC2 texture compression (docs/textures.md T3c): what the pack tools store as a texture entry's format 1 (RGB) or
// 2 (RGBA, EAC alpha), and what the engine uploads as it is (GLES 3.0 has both). A 4x4 block is 8 bytes (RGB) or 16
// (RGBA): an eighth or a quarter of RGBA8. The encoder is etcpak's (third_party/etcpak).
#pragma once

#include <cstddef>
#include <cstdint>
#include <vector>

namespace alia::asset {

enum class Etc2 : uint8_t { Rgb = 1, Rgba = 2 };  // the texture entry's format value

// Bytes of one level of w x h (blocks of 4x4, a partial block at the right and top counts whole).
size_t etc2_level_bytes(int w, int h, Etc2 format);
// Levels of a full mip chain for w x h (down to 1x1), as GL counts them.
int mip_levels(int w, int h);

// rgba: w * h * 4 bytes, top row first. Returns the levels (the image, then each half of the last, down to 1x1 with
// mipmaps), each stored bottom row first: GL's order, so the engine uploads them without touching them. Mip levels
// average 2x2 pixels weighted by alpha (clear pixels don't darken the edges of a cutout).
std::vector<std::vector<uint8_t>> encode_etc2(int w, int h, const uint8_t* rgba, Etc2 format, bool mipmaps);

// Whether any pixel is less than opaque (RGBA is needed to keep it).
bool has_alpha(int w, int h, const uint8_t* rgba);

}  // namespace alia::asset
