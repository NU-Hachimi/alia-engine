// L3: the handheld scene pipeline (docs/architecture.md §1, §2): one pass into the
// low-resolution scene target, then the final pass puts it on the output.
//
// Scene pass, in order:
//   1. sky: a vertical gradient by elevation (no geometry, no depth), or the camera's image
//   2. meshes: forward, per-vertex lighting from one of two directional lights, colours from
//      a 32-entry palette (so a new Look is one palette upload) or baked per-vertex RGB;
//      distance fog in quantized steps (the N64 / PS1 banding) and a height ("ground") fog
//   3. overlay: an optional full-screen tint (damage flash)
//   4. HUD: rectangles and 5x7 text in scene pixels, alpha blended, so it scales with the scene
//
// The game hands over a draw list each frame (camera, lights, fog, instances, HUD); this
// layer knows nothing about where it came from (ECS, a g3d frame, Python).
#pragma once

#include <array>
#include <cstdint>
#include <span>
#include <string>
#include <vector>

#include "rhi/rhi.hpp"

namespace alia::render {

enum class Light : uint8_t {
    Sun = 0,
    Character = 1,
    Unlit = 2,     // as an instance override: no lighting, whatever the material says
    Material = 3,  // as an instance override: the material's own light (the default)
};

// "No palette colour": a material's palette_index or an instance's tint that keeps the mesh's own colours. Every
// palette index 0..31 is a colour (0 is black), so this is outside them (Python: None).
constexpr uint8_t kMeshColours = 0xFF;

// The handheld shading model (docs/api.md §2), not PBR. shading, color and palette_index are
// baked into a mesh's vertices when the mesh is built; the rest is read at every draw, so
// update_material() changes them for meshes that already exist.
enum class Shading : uint8_t { Flat, Smooth, Unlit };  // face normals / averaged normals / no lighting
enum class ColorSource : uint8_t { Palette, Vertex, Texture };  // Texture: the material's texture (docs/textures.md)
// Cutout: texture alpha < 0.5 isn't drawn. Add: added to what's behind (colour x alpha x opacity: glows, sparks), after
// everything else, in any order (so instanced), both sides, fading and fogging towards black (nothing added).
enum class AlphaMode : uint8_t { Opaque, Blend, Cutout, Add };

struct Material {
    Shading shading = Shading::Flat;
    ColorSource color = ColorSource::Palette;
    uint8_t palette_index = kMeshColours;  // 0..31: the whole part in this colour; kMeshColours: the mesh's own
    Light light = Light::Sun;   // Sun or Character
    float ambient = -1, diffuse = -1;  // negative: the light's own values
    float emissive = 0;         // 0..1: blend from lit towards the unlit colour
    AlphaMode alpha_mode = AlphaMode::Opaque;
    float opacity = 1;          // Blend and Add
    bool double_sided = false;
    bool fog = true, ground_fog = true;
    // ColorSource::Texture: a texture bound with bind_texture() (0 or not bound: magenta, the "missing texture"
    // colour; bound to nothing yet, like the camera before its first frame: black). The colour is the
    // texture, times the instance's tint (a palette colour) when it has one, then lit like any other.
    uint32_t texture = 0;
    // The part of the texture the mesh's uv 0..1 covers (u0, v0, u1, v1; top-left origin): a frame of a sprite
    // sheet. Read at every draw, so update_material switches frames without uploading anything.
    std::array<float, 4> uv_rect{0, 0, 1, 1};
    // Metres towards the eye, each vertex along its own line of sight: on the screen nothing moves, only the depth
    // test sees it nearer (a glow sprite in front of the lamp it sits on instead of cut by it). 0: off.
    float depth_offset = 0;
};

// A run of triangles drawn with one material.
struct Submesh {
    uint32_t first_tri = 0, tri_count = 0;
    uint32_t material = 0;  // 0: the default material (below)
};

// Mesh geometry: positions and triangles, and the colours the materials can use: a palette
// index per triangle and/or RGB per vertex. Without submeshes the whole mesh is one part with
// the default material, which picks from what the mesh has: tri_palette -> flat, palette colours;
// vertex_rgb -> smooth, vertex colours.
struct MeshDesc {
    std::span<const float> positions;     // xyz, metres
    std::span<const uint16_t> indices;    // triangles, counter-clockwise front faces
    std::span<const uint8_t> tri_palette;
    std::span<const uint8_t> vertex_rgb;
    bool double_sided = false;            // all parts double-sided, whatever their materials say
    std::span<const Submesh> submeshes = {};  // empty: one part, default material
    std::span<const float> uv = {};       // u, v per vertex (textured parts): 0, 0 the image's top-left corner
};

// Billboards turn to the camera when drawn: the model's rotation is replaced (its position and scale kept), so that
// the mesh's +Z faces the camera and its +X is the screen's right (a sprite: kit.sprite, a quad in the XY plane).
enum class Billboard : uint8_t {
    None,
    Upright,  // turns about +Y only, stays vertical (HD-2D characters, coins, trees)
    Full,     // faces the view plane (particles, glows); spin turns it in that plane
};

struct Instance;
// A billboard's model for a view looking along `forward` (unit): its position and axis scales kept, its rotation
// replaced (Billboard above). Nothing for Billboard::None.
void face_camera(Billboard mode, float spin, const std::array<float, 3>& forward, std::array<float, 12>& model);

struct Instance {
    uint32_t mesh = 0;
    std::array<float, 12> model{1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0};  // row-major 3x4: p' = R p + t
    uint8_t tint = kMeshColours;  // palette index 0..31 replacing the palette colours; kMeshColours keeps them
    Light light = Light::Material;
    bool ground_fog = true;  // false: never sinks into the ground fog (hit flashes), whatever the material says
    float fade = 0;          // 0..1 towards the fog colour; 1 is exactly the fog colour
    Billboard billboard = Billboard::None;
    float spin = 0;          // Full billboards: radians in the view plane, counter-clockwise
    // Textured parts: this part of the texture instead of the material's uv_rect (u0, v0, u1, v1, top-left origin;
    // a sprite's frame in an atlas, per instance). All 0: the material's.
    std::array<float, 4> uv_rect{0, 0, 0, 0};
};

struct DirLight {
    std::array<float, 3> travel{0.35f, -0.82f, 0.45f};  // direction the light travels (away from the source); any length
    float ambient = 0.5f, diffuse = 0.5f;
};

struct HudCmd {
    enum Kind : uint8_t { Rect, Text, Image } kind = Rect;
    float x = 0, y = 0, w = 0, h = 0;  // scene pixels, top-left origin; text: w = scale
    uint32_t color = 0xFFFFFFFF;       // 0xRRGGBBAA (Image: multiplies the image)
    uint32_t shadow = 0;               // text: drop shadow 1 scaled pixel down-right (alpha 0 = none)
    std::string text;
    // Image: an RGBA8 texture (RHI convention: top row at v = 1), its size, and the part drawn (0..1, top-left origin).
    rhi::TextureH texture{};
    int tex_w = 0, tex_h = 0;
    bool linear = false;
    float u0 = 0, v0 = 0, u1 = 1, v1 = 1;
};

enum class LensBackground : uint8_t { Off, Cover, Fit };

struct FrameDesc {
    // Camera: yaw 0 faces +Z, positive pitch looks up; fov is horizontal.
    std::array<float, 3> eye{0, 2, 0};
    float yaw = 0, pitch = 0, fov_x = 1.309f, near_plane = 0.5f, far_plane = 120;
    // Sky: horizon colour at the horizon, top colour sky_span radians above it (0xRRGGBB).
    uint32_t sky_top = 0x4060A0, sky_horizon = 0xA0B0C0;
    float sky_span = 0.55f;
    // Distance fog by view depth: none before fog_near, full at fog_full, fog_steps bands (0: no fog).
    uint32_t fog_color = 0xA0B0C0;
    float fog_near = 40, fog_full = 110;
    int fog_steps = 16;
    // Ground fog: amount * low^2 * min(1, distance / ground_ramp), low = clamp(1 - y / ground_top).
    float ground_fog = 0, ground_top = 9, ground_ramp = 30;
    DirLight sun, character;
    uint32_t overlay = 0;  // 0xRRGGBBAA full-screen tint after the meshes, under the HUD
    // The camera's image instead of the sky (set_lens_image): Cover fills the scene and crops, Fit shows
    // all of it with black bars; black while there is no image.
    LensBackground lens_background = LensBackground::Off;
};

struct PipelineStats {
    uint32_t instances = 0, culled = 0, triangles = 0, draws = 0;
};

// The palette before a game sets its own (docs/api.md §1.2): 0 black, 1 white, then greys, the hues,
// earth, foliage and sky tones. A game with a look of its own replaces it with set_palette.
inline constexpr uint8_t kDefaultPalette[32 * 3] = {
    0, 0, 0,        255, 255, 255,  200, 200, 200,  140, 140, 140,  80, 80, 80,     35, 35, 40,     // 0-5: black, white, greys
    220, 60, 50,    240, 140, 40,   245, 210, 70,   120, 200, 70,   50, 140, 70,    60, 190, 190,   // 6-11: red, orange, yellow, lime, green, teal
    70, 150, 230,   50, 70, 170,    150, 80, 200,   230, 90, 170,   250, 170, 180,  130, 80, 50,    // 12-17: blue, navy, violet, magenta, pink, brown
    200, 160, 110,  240, 225, 190,  90, 120, 60,    60, 85, 45,     150, 140, 130,  100, 95, 105,   // 18-23: tan, cream, grass, forest, stone, slate
    170, 210, 240,  110, 150, 200,  255, 240, 150,  255, 120, 90,   120, 240, 255,  200, 255, 140,  // 24-29: sky, dusk blue, glow yellow, coral, glow cyan, glow lime
    255, 160, 240,  250, 250, 250};                                                                // 30-31: glow pink, near-white

class HandheldPipeline {
public:
    static constexpr int kPaletteSize = 32;

    bool init(rhi::Device& dev, int width, int height, std::string* error);
    void shutdown(rhi::Device& dev);

    // Materials: ids start at 1; 0 is the default material (MeshDesc). A mesh's parts must name
    // materials that exist when the mesh is built.
    uint32_t create_material(const Material& m, std::string* error);
    bool update_material(uint32_t id, const Material& m, std::string* error);
    bool has_material(uint32_t id) const { return id >= 1 && id < materials_.size() && material_live_[id]; }
    const Material* material(uint32_t id) const { return id < materials_.size() && material_live_[id] ? &materials_[id] : nullptr; }
    // Frees a material no mesh uses any more (false and why otherwise); its id may be given to a new one.
    bool destroy_material(uint32_t id, std::string* error);

    // Meshes: ids start at 1. update_mesh replaces the geometry (dynamic meshes: ropes, trails).
    uint32_t create_mesh(rhi::Device& dev, const MeshDesc& desc, std::string* error);
    bool update_mesh(rhi::Device& dev, uint32_t id, const MeshDesc& desc, std::string* error);
    void destroy_mesh(rhi::Device& dev, uint32_t id);
    bool has_mesh(uint32_t id) const;

    void set_palette(rhi::Device& dev, std::span<const uint8_t> rgb);  // up to 32 RGB triples
    // Textures for materials (Material::texture): the engine's texture ids -> GPU textures; unbind on destroy.
    void bind_texture(uint32_t id, rhi::TextureH texture, bool linear);
    void unbind_texture(uint32_t id) { std::erase_if(bound_textures_, [id](const auto& b) { return b.id == id; }); }
    // The camera's image for lens_background ({}: none, drawn black).
    void set_lens_image(rhi::TextureH image, int width, int height) { lens_ = image, lens_w_ = width, lens_h_ = height; }

    // Renders the scene target. Instances are frustum-culled by their bounding spheres. Opaque
    // instances of the same mesh with the same light and ground fog are drawn together, one
    // instanced draw per part (each keeps its own transform, tint and fade); translucent parts
    // are drawn one by one, back to front.
    void render(rhi::Device& dev, const FrameDesc& frame, std::span<const Instance> instances,
                std::span<const HudCmd> hud);
    // The same into another target of any size (photos at a higher resolution): the view keeps its
    // horizontal field of view, the HUD its scene-pixel layout, scaled up (nearest: blocky, like the screen).
    // The target needs a depth attachment.
    void render_into(rhi::Device& dev, rhi::TargetH target, int width, int height, const FrameDesc& frame,
                     std::span<const Instance> instances, std::span<const HudCmd> hud);

    rhi::TextureH color() const { return color_; }
    rhi::TargetH target() const { return target_; }
    int width() const { return w_; }
    int height() const { return h_; }
    const PipelineStats& stats() const { return stats_; }

    struct InstanceData {  // attributes 3-6 (and 8, textured) of the instanced mesh pipeline
        float model[12];
        float tint, fade, unused[2];
        float uv_rect[4];  // x, y, w, h; w = 0: the material's
    };

private:
    std::vector<InstanceData> instance_data_;
    struct Part {
        uint32_t first_vertex = 0, vertex_count = 0, material = 0;
    };
    struct Mesh {
        rhi::BufferH vb;
        uint32_t vertex_count = 0, capacity = 0;
        float center[3] = {0, 0, 0}, radius = 0;  // bounding sphere in mesh space
        bool double_sided = false;
        bool live = false;
        std::vector<Part> parts;
    };
    static bool check_material(const Material& m, std::string* error);
    // render_into's per-frame lists, kept so their memory is reused.
    struct Group {
        uint32_t mesh;
        Light light;
        bool ground_fog;
        uint32_t first, count;  // in members_
        int32_t next;           // the next group of the same mesh (-1: none)
    };
    struct Translucent {
        const Mesh* mesh;
        const Part* part;
        const Instance* instance;
        float depth;
    };
    std::vector<Instance> faced_;          // billboards turned to face the camera
    std::vector<Group> groups_;
    std::vector<int32_t> group_head_;      // by mesh index: its first group this frame (-1 between frames)
    std::vector<std::pair<uint32_t, const Instance*>> visible_;  // group, instance
    std::vector<const Instance*> members_;  // the groups' instances, each group's together
    std::vector<Translucent> translucent_;
    bool build(rhi::Device& dev, Mesh& m, const MeshDesc& desc, std::string* error);
    void draw_hud(rhi::Device& dev, std::span<const HudCmd> hud);

    int w_ = 0, h_ = 0;
    rhi::TextureH color_, depth_, palette_, font_;
    rhi::TargetH target_;
    rhi::PipelineH sky_, mesh_, mesh_two_sided_, blend_, blend_two_sided_, overlay_, hud_, lens_bg_, hud_image_;
    rhi::TextureH lens_;
    int lens_w_ = 0, lens_h_ = 0;
    rhi::PipelineH instanced_, instanced_two_sided_;
    // The same six for textured parts (TEXTURED in the shaders: lit per vertex, textured per pixel).
    rhi::PipelineH tex_mesh_, tex_mesh_two_sided_, tex_blend_, tex_blend_two_sided_, tex_instanced_, tex_instanced_two_sided_;
    rhi::PipelineH add_, tex_add_, add_instanced_, tex_add_instanced_;  // AlphaMode::Add: both sides, no depth write
    rhi::TextureH missing_, black_;  // a textured part whose texture isn't there / is bound but empty (the camera)
    struct BoundTexture {
        uint32_t id;
        rhi::TextureH texture;
        bool linear;
    };
    std::vector<BoundTexture> bound_textures_;
    rhi::BufferH hud_vb_, instance_vb_;
    size_t instance_capacity_ = 0;
    size_t hud_capacity_ = 0;
    std::vector<Mesh> meshes_;  // index = id - 1
    std::vector<Material> materials_{Material{}};  // index = id; [0]: the default material
    std::vector<bool> material_live_{true};         // false: destroyed, the slot free for create_material
    PipelineStats stats_;
};

}  // namespace alia::render
