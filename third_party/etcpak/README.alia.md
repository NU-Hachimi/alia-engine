# etcpak (vendored)

The ETC2 block encoder from etcpak by Bartosz Taudul (BSD 3-clause, LICENSE.txt),
https://github.com/wolfpld/etcpak, commit c1339e71a19687ea02536c491ec6fc8493c58e80 (2026-12-14).

Only the encoder's files are here, unchanged: ProcessRGB (CompressEtc2Rgb, CompressEtc2Rgba), Tables, Dither and
the headers they include. The engine calls them from src/asset/etc2.cpp (docs/textures.md T3c); its own tool,
mipmaps and image loading aren't used.
