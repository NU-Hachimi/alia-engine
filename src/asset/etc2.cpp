#include "asset/etc2.hpp"

#include <algorithm>
#include <cstring>

#include "ProcessRGB.hpp"  // third_party/etcpak

namespace alia::asset {

size_t etc2_level_bytes(int w, int h, Etc2 format) {
    return size_t((w + 3) / 4) * size_t((h + 3) / 4) * (format == Etc2::Rgba ? 16 : 8);
}

int mip_levels(int w, int h) {
    int n = 1;
    for (int s = std::max(w, h); s > 1; s /= 2) n++;
    return n;
}

bool has_alpha(int w, int h, const uint8_t* rgba) {
    for (size_t i = 3; i < size_t(w) * h * 4; i += 4)
        if (rgba[i] != 255) return true;
    return false;
}

namespace {

// The next level: floor(w / 2) x floor(h / 2) (at least 1), each pixel the alpha-weighted mean of the 2x2 (or, at an
// odd edge, the 1x2 / 2x1) pixels it covers.
std::vector<uint8_t> half(int w, int h, const std::vector<uint8_t>& src, int* ow, int* oh) {
    const int nw = std::max(1, w / 2), nh = std::max(1, h / 2);
    std::vector<uint8_t> out(size_t(nw) * nh * 4);
    for (int y = 0; y < nh; y++)
        for (int x = 0; x < nw; x++) {
            uint32_t rgb[3] = {0, 0, 0}, plain[3] = {0, 0, 0}, a = 0, n = 0;
            for (int dy = 0; dy < 2; dy++)
                for (int dx = 0; dx < 2; dx++) {
                    const int sx = std::min(2 * x + dx, w - 1), sy = std::min(2 * y + dy, h - 1);
                    const uint8_t* p = &src[(size_t(sy) * w + sx) * 4];
                    for (int c = 0; c < 3; c++) rgb[c] += uint32_t(p[c]) * p[3], plain[c] += p[c];
                    a += p[3], n++;
                }
            uint8_t* o = &out[(size_t(y) * nw + x) * 4];
            for (int c = 0; c < 3; c++) o[c] = uint8_t(a ? (rgb[c] + a / 2) / a : (plain[c] + n / 2) / n);
            o[3] = uint8_t((a + n / 2) / n);
        }
    *ow = nw, *oh = nh;
    return out;
}

// One level: flipped to bottom row first, padded to whole blocks by repeating the last column and row, as BGRA (the
// order etcpak reads), then encoded.
std::vector<uint8_t> encode_level(int w, int h, const std::vector<uint8_t>& rgba, Etc2 format) {
    const int pw = (w + 3) / 4 * 4, ph = (h + 3) / 4 * 4;
    std::vector<uint32_t> bgra(size_t(pw) * ph);
    for (int y = 0; y < ph; y++)
        for (int x = 0; x < pw; x++) {
            const int sx = std::min(x, w - 1), sy = h - 1 - std::min(y, h - 1);  // row y of GL's order
            const uint8_t* p = &rgba[(size_t(sy) * w + sx) * 4];
            const uint8_t px[4] = {p[2], p[1], p[0], p[3]};
            std::memcpy(&bgra[size_t(y) * pw + x], px, 4);
        }
    const uint32_t blocks = uint32_t(pw / 4) * uint32_t(ph / 4);
    std::vector<uint64_t> out(size_t(blocks) * (format == Etc2::Rgba ? 2 : 1));
    if (format == Etc2::Rgba) CompressEtc2Rgba(bgra.data(), out.data(), blocks, size_t(pw), true);
    else CompressEtc2Rgb(bgra.data(), out.data(), blocks, size_t(pw), true);
    std::vector<uint8_t> bytes(out.size() * 8);
    std::memcpy(bytes.data(), out.data(), bytes.size());
    return bytes;
}

}  // namespace

std::vector<std::vector<uint8_t>> encode_etc2(int w, int h, const uint8_t* rgba, Etc2 format, bool mipmaps) {
    std::vector<std::vector<uint8_t>> levels;
    if (w <= 0 || h <= 0 || !rgba) return levels;
    std::vector<uint8_t> img(rgba, rgba + size_t(w) * h * 4);
    const int n = mipmaps ? mip_levels(w, h) : 1;
    for (int i = 0; i < n; i++) {
        levels.push_back(encode_level(w, h, img, format));
        if (i + 1 < n) img = half(w, h, img, &w, &h);
    }
    return levels;
}

}  // namespace alia::asset
