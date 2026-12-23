// L6: the engine as a game sees it. Owns the surface (window or headless), the GPU device
// and the handheld pipeline; each frame the game fills a draw list and calls end_frame().
//
//   Engine e; e.open(config, &err);
//   while (e.poll()) {
//       ... read e.input(), update the game ...
//       e.frame() = {...};  e.draw(instance) ...;  e.hud_text(...);
//       e.end_frame();      // render, final pass, present
//   }
//
// Games normally don't write this loop: runtime::run() (app.hpp) owns it, with a fixed logic
// step, and opens the engine from the cart manifest and the run options.
#pragma once

#include <future>
#include <map>
#include <memory>
#include <string>
#include <vector>

#include "audio/device.hpp"
#include "audio/mixer.hpp"
#include "core/image.hpp"
#include "runtime/actions.hpp"
#include "runtime/lens.hpp"
#include "runtime/motion.hpp"
#include "runtime/rumble.hpp"
#include "platform/surface.hpp"
#include "render/final_pass.hpp"
#include "render/handheld.hpp"
#include "world/world.hpp"

namespace alia::asset {
class Pack;
}

namespace alia::runtime {

struct Config {
    std::string title = "alia-engine";
    std::string app_id = "pad.alia.engine";
    int width = 1280, height = 720;          // window (or headless output) size
    int internal_w = 640, internal_h = 360;  // scene resolution
    int rotation = 0;                        // final pass rotation, clockwise degrees
    bool headless = false;
    bool vsync = true;
    // The platform's rules (the Alia Pad SDK's alia.runtime; the Python module fills them in when the SDK is there):
    std::string keymap;              // the PC keyboard as a gamepad (platform/keymap.hpp); ALIA_KEYMAP overrides
    int audio_frames = 512;          // [audio] game_quantum: the buffer the output stream asks for
    std::string audio_role = "Game"; // [audio] role: the stream's role for the system's mixer
};

struct FrameTiming {
    double cpu_ms = 0;      // end_frame(), all of it
    double submit_ms = 0;   // end_frame() up to the swap: building and submitting the frame
    double present_ms = 0;  // the swap itself (waits for vsync in a window)
    double frame_ms = 0;    // between the last two end_frame() calls
};

class Engine {
public:
    Engine();
    ~Engine();
    bool open(const Config& cfg, std::string* error);
    void close();
    bool is_open() const { return bool(dev_); }

    // Events and input; false once the user asked to quit. With carry_pressed, button presses
    // add up across polls until clear_pressed() (the runtime clears them after each logic
    // step, so a press lands in exactly one step even when a frame runs zero or two steps).
    bool poll(bool carry_pressed = false);
    void clear_pressed() { input_.pressed = 0; }
    // The runtime, after each logic step: presses and motion samples start again for the next one.
    void end_step() { clear_pressed(); motion_.end_step(); }
    // Sound (docs/api.md §7): the mixer always exists; the device only in a window (headless runs,
    // tests and tools over adb stay silent and can mix() by hand).
    audio::Mixer& mixer() { return mixer_; }
    const audio::Device& audio_device() const { return audio_device_; }
    uint32_t load_sound(const std::string& path, std::string* error);  // a WAV, relative to the cart's content/
    uint32_t load_sound(const std::vector<uint8_t>& wav, std::string* error);
    // Named actions bound to buttons and sticks (actions.hpp); read them against input().
    ActionMap& actions() { return actions_; }
    // The gamepad's motors (rumble.hpp, docs/api.md §7): low, high 0..1 for ms from now (0: stop), or a pattern of
    // steps, replacing what was playing; poll() sends what's due. They return can_rumble() (the pattern false on bad
    // steps, with error). close() stops the motors; rumble_resync() after the cart was frozen.
    bool rumble(float low, float high, int ms);
    bool rumble_pattern(std::vector<Rumble::Step> steps, bool loop, std::string* error);
    Rumble& rumble_state() { return rumble_; }
    std::array<float, 2> rumble_level() const;
    void rumble_resync() { rumble_.resync(); }
    bool can_rumble() const { return surface_ && surface_->can_rumble(); }
    const platform::InputState& input() const { return input_; }
    // The gamepad's motion sensors (motion.hpp), off until enabled; samples taken in poll(), per logic step.
    Motion& motion() { return motion_; }
    // The handheld's camera, the lens (lens.hpp, docs/camera.md): updated in poll(), drawn by end_frame().
    Lens& lens() { return lens_; }
    void close_lens() { if (dev_) lens_.close(*dev_); }

    uint32_t create_material(const render::Material& m, std::string* error) { return pipeline_.create_material(m, error); }
    bool destroy_material(uint32_t id, std::string* error) { return pipeline_.destroy_material(id, error); }
    bool update_material(uint32_t id, const render::Material& m, std::string* error) {
        return pipeline_.update_material(id, m, error);
    }
    // A material as it is now (to change a field and update_material it back); null when there is none.
    const render::Material* material(uint32_t id) const { return pipeline_.material(id); }
    uint32_t create_mesh(const render::MeshDesc& desc, std::string* error);
    bool update_mesh(uint32_t id, const render::MeshDesc& desc, std::string* error);
    void destroy_mesh(uint32_t id);
    // Everything in a resource pack (docs/formats.md): textures first, then the materials that name
    // them, the meshes whose parts name those, and the rigs; name -> id for each. Relative paths are
    // taken from the cart's content directory (asset::content_path). On an error nothing is left
    // behind. A material naming a texture the pack doesn't have draws magenta (and says so in the log).
    struct Assets {
        std::map<std::string, uint32_t> meshes, materials, textures, rigs;
    };
    bool load_assets(const std::string& path, Assets* out, std::string* error);
    bool load_assets(std::vector<uint8_t> pack_bytes, Assets* out, std::string* error);
    // The meshes, materials and textures (not the rigs: load_rigs), as before load_assets.
    bool load_pack(const std::string& path, std::map<std::string, uint32_t>* meshes,
                   std::map<std::string, uint32_t>* materials, std::string* error);
    // Every rig in a pack -> world rig ids by name (World::add_rig). Rigs name their meshes; spawning
    // resolves them against every mesh loaded by name so far (mesh_named).
    bool load_rigs(const std::string& path, std::map<std::string, uint32_t>* out, std::string* error);
    bool load_rigs(std::vector<uint8_t> pack_bytes, std::map<std::string, uint32_t>* out, std::string* error);
    uint32_t mesh_named(const std::string& name) const {
        auto it = mesh_names_.find(name);
        return it == mesh_names_.end() ? 0 : it->second;
    }
    bool load_meshes(const std::string& path, std::map<std::string, uint32_t>* out, std::string* error) {
        std::map<std::string, uint32_t> materials;
        return load_pack(path, out, &materials, error);
    }
    void set_palette(std::span<const uint8_t> rgb);

    render::FrameDesc& frame() { return frame_; }
    // The world (docs/api.md §3): drawn every end_frame(), interpolated by alpha (the runtime sets
    // it before render(); 1 = the current state, which is what tools without the runtime get).
    world::World& world() { return world_; }
    void set_alpha(float alpha) { alpha_ = alpha; }
    void draw(const render::Instance& in) { instances_.push_back(in); }
    void hud_rect(float x, float y, float w, float h, uint32_t color);
    void hud_text(float x, float y, std::string text, uint32_t color, float scale, uint32_t shadow);
    // The camera's image in a HUD box: fit false crops it to fill the box, true shows all of it, centred
    // (black while there is none); color multiplies it (0xRRGGBBAA).
    void hud_lens(float x, float y, float w, float h, bool fit, uint32_t color);

    // Photos (docs/camera.md): the lens's photo alone, or composited like a game's photo mode: the frame
    // shown when it was asked for, rendered again at width x height with the full-resolution photo in place
    // of the live camera image; scene false leaves the 3D world out (the photo fills the background), hud
    // false the HUD. Asynchronous: photo(id) until done.
    uint32_t take_photo(bool scene, bool hud, int width, int height);
    const Lens::Photo* photo(uint32_t id) const;

    // Textures (docs/textures.md): ids from 1; kLensTexture is the lens's image. A texture loading in
    // the background (load_texture_async) has ready false until poll() uploads it, or an error.
    static constexpr uint32_t kLensTexture = 0xFFFFFFFFu;
    struct TextureOptions {
        bool linear = false;   // filter: linear (photos), else nearest (sharp texels)
        bool repeat = false;   // tiles outside 0..1 (else the edge)
        bool mipmaps = false;  // a mip chain: no shimmer when seen small (a tiled floor far away); a third more memory
    };
    struct TextureInfo {
        int width = 0, height = 0;
        bool linear = false, repeat = false, mipmaps = false, ready = false;
        std::string error;
        // An atlas's named parts (docs/textures.md T3b): u0, v0, u1, v1 (0..1, top-left origin), ready for a
        // material's uv_rect or hud_image's src. Empty for other textures.
        std::map<std::string, std::array<float, 4>> regions;
        uint8_t format = 0;          // 0 RGBA8; 1 ETC2 RGB, 2 ETC2 RGBA (from a pack, docs/textures.md T3c)
        size_t compressed_bytes = 0;  // ETC2: all its levels
        size_t gpu_bytes() const {
            return format ? compressed_bytes : size_t(width) * height * 4 * (mipmaps ? 4 : 3) / 3;
        }
    };
    // A file relative to the cart's content/ (asset::content_path), whole.
    static bool read_content(const std::string& path, std::vector<uint8_t>* out, std::string* error);
    uint32_t load_texture(const std::vector<uint8_t>& png_or_jpeg, int max_side, TextureOptions opts, std::string* error);
    uint32_t load_texture_async(std::vector<uint8_t> png_or_jpeg, int max_side, TextureOptions opts);
    uint32_t create_texture(int width, int height, const uint8_t* rgba, TextureOptions opts, std::string* error);
    bool update_texture(uint32_t id, const uint8_t* rgba, size_t size, std::string* error);
    // Only a rectangle (x, y from the top-left): w * h * 4 bytes.
    bool update_texture_rect(uint32_t id, int x, int y, int w, int h, const uint8_t* rgba, size_t size, std::string* error);
    void destroy_texture(uint32_t id);
    const TextureInfo* texture_info(uint32_t id) const;
    size_t texture_bytes() const { return texture_bytes_; }  // on the GPU, all textures (RGBA8 or ETC2)
    // A texture in a HUD box (the same rules as hud_lens); src: the part of it (0..1, top-left origin).
    // Nothing while it isn't loaded.
    void hud_image(uint32_t texture, float x, float y, float w, float h, bool fit, uint32_t color,
                   std::array<float, 4> src = {0, 0, 1, 1});
    void end_frame();

    // Waits until the GPU has finished everything submitted so far (benchmarks: a 1-pixel read-back).
    void finish();

    // Writes the last frame as PNG: the output (headless), or the scene target (windows, or
    // scene_only).
    bool screenshot(const std::string& png_path, bool scene_only, std::string* error);

    int scene_width() const { return pipeline_.width(); }
    int scene_height() const { return pipeline_.height(); }
    const render::PipelineStats& stats() const { return pipeline_.stats(); }
    const FrameTiming& timing() const { return timing_; }
    std::string describe() const;

private:
    Config cfg_;
    std::unique_ptr<platform::Surface> surface_;
    ActionMap actions_;
    audio::Mixer mixer_;
    audio::Device audio_device_;
    std::unique_ptr<rhi::Device> dev_;
    render::HandheldPipeline pipeline_;
    render::FinalPass final_;
    rhi::TextureH out_tex_;  // headless output
    rhi::TargetH out_target_;
    render::FrameDesc frame_;
    world::World world_;
    std::map<std::string, uint32_t> mesh_names_;  // every mesh loaded from a pack, by name
    float alpha_ = 1.0f;
    platform::InputState input_;
    Motion motion_;
    Rumble rumble_;
    void pump_rumble();
    Lens lens_;
    struct Tex {
        TextureInfo info;
        rhi::TextureH handle;
        std::future<std::pair<Image, std::string>> pending;  // load_texture_async: decoding on another thread (or why not)
    };
    std::map<uint32_t, Tex> textures_;
    uint32_t next_texture_ = 1;
    size_t texture_bytes_ = 0;
    void upload(uint32_t id, Tex& t, const Image& img);
    void upload_etc2(uint32_t id, Tex& t, const asset::TextureData& d);
    uint32_t new_texture(TextureOptions opts);
    bool load_assets(const asset::Pack& pack, const std::string& where, bool with_rigs, Assets* out, std::string* error);
    struct Composite {
        bool scene = true, hud = false, snapshot_pending = true;
        int width = 0, height = 0;
        render::FrameDesc frame;
        std::vector<render::Instance> instances;
        std::vector<render::HudCmd> hud_cmds;
        std::future<std::pair<Image, std::string>> decode;
        std::future<std::vector<uint8_t>> encode;
        Lens::Photo result;
    };
    std::map<uint32_t, Composite> composites_;
    void update_composites();
    void render_composite(Composite& c, const Image& photo);
    void push_image(render::HudCmd c, rhi::TextureH tex, int tw, int th, bool linear, bool fit);
    std::vector<render::Instance> instances_;
    std::vector<render::HudCmd> hud_;
    FrameTiming timing_;
    double last_end_ = 0;
};

}  // namespace alia::runtime
