// L7: the alia_engine Python module (docs/architecture.md §2). A thin layer over
// runtime::Engine; geometry goes in as bytes (array('f', ...).tobytes(), struct.pack), and
// the frame is one draw list per end_frame(), so Python crosses into C++ a few dozen times
// per frame rather than per vertex.
// nanobind (Python.h) first: it defines feature macros the system headers must see.
#include <nanobind/nanobind.h>
#include <nanobind/stl/array.h>
#include <nanobind/stl/map.h>
#include <nanobind/stl/optional.h>
#include <nanobind/stl/pair.h>
#include <nanobind/stl/string.h>
#include <nanobind/stl/tuple.h>
#include <nanobind/stl/vector.h>

#include <cstring>
#include <stdexcept>

#include "asset/etc2.hpp"
#include "core/image.hpp"
#include "core/log.hpp"
#include "runtime/app.hpp"
#include "runtime/engine.hpp"
#include "runtime/locale.hpp"
#include "runtime/saves.hpp"
#include "world/rig.hpp"

namespace nb = nanobind;
using namespace nb::literals;
using namespace alia;

namespace {

template <class T>
std::span<const T> view(const nb::bytes& b, const char* what) {
    if (b.size() % sizeof(T)) throw nb::value_error((std::string(what) + ": size is not a multiple of the element").c_str());
    return {reinterpret_cast<const T*>(b.data()), b.size() / sizeof(T)};
}

struct Mesh {
    nb::bytes positions, indices;
    std::optional<nb::bytes> tri_palette, vertex_rgb;
    bool double_sided = false;
    std::vector<render::Submesh> submeshes;
    std::optional<nb::bytes> uv;

    render::MeshDesc desc() const {
        render::MeshDesc d;
        d.positions = view<float>(positions, "positions");
        d.indices = view<uint16_t>(indices, "indices");
        if (tri_palette) d.tri_palette = view<uint8_t>(*tri_palette, "tri_palette");
        if (vertex_rgb) d.vertex_rgb = view<uint8_t>(*vertex_rgb, "vertex_rgb");
        d.double_sided = double_sided;
        d.submeshes = submeshes;
        if (uv) d.uv = view<float>(*uv, "uv");
        return d;
    }
};

// The platform's rules, from the Alia Pad SDK (its Python package `alia`: on the handheld, in the simulator, and in
// `alia run`'s layout): [audio] for the output stream, [keyboard] for the PC keyboard (platform/keymap.hpp's format).
// Without the SDK (or an older one without these), the engine's defaults; a bad value is skipped with a warning.
std::string names(nb::handle v) {
    if (nb::isinstance<nb::str>(v)) return nb::cast<std::string>(v);
    std::string out;
    for (nb::handle k : v) out += (out.empty() ? "" : ",") + nb::cast<std::string>(k);
    return out;
}

void platform_rules(runtime::Config& c) {
    nb::object rt;
    try {
        rt = nb::module_::import_("alia.runtime");
    } catch (nb::python_error&) {
        ALIA_INFO("no Alia Pad SDK (alia.runtime): the engine's defaults for sound and the keyboard");
        return;
    }
    try {
        if (nb::hasattr(rt, "audio")) {
            nb::dict a = nb::cast<nb::dict>(rt.attr("audio")());
            if (a.contains("game_quantum")) c.audio_frames = nb::cast<int>(a["game_quantum"]);
            if (a.contains("role")) c.audio_role = nb::cast<std::string>(a["role"]);
        }
        if (nb::hasattr(rt, "keyboard")) {
            nb::dict k = nb::cast<nb::dict>(rt.attr("keyboard")());
            std::string map;
            auto add = [&](const std::string& name, nb::handle keys) { map += (map.empty() ? "" : ";") + name + "=" + names(keys); };
            for (const char* b : {"south", "east", "west", "north", "l1", "r1", "l2", "r2", "l3", "r3", "select", "start",
                                  "up", "down", "left", "right"})
                if (k.contains(b)) add(b, k[b]);
            for (auto [stick, prefix] : {std::pair{"left_stick", "l"}, std::pair{"right_stick", "r"}}) {
                if (!k.contains(stick)) continue;
                nb::dict d = nb::cast<nb::dict>(k[stick]);
                for (auto [dir, axis] : {std::pair{"left", "x-"}, std::pair{"right", "x+"}, std::pair{"up", "y-"}, std::pair{"down", "y+"}})
                    if (d.contains(dir)) add(std::string(prefix) + axis, d[dir]);
            }
            if (k.contains("half_tilt")) add("half", k["half_tilt"]);
            c.keymap = map;
        }
    } catch (const std::exception& e) {
        ALIA_WARN("the Alia Pad SDK's alia.runtime: %s; the engine's defaults where it failed", e.what());
    }
}

class PyEngine {
public:
    explicit PyEngine(runtime::Config c) {
        platform_rules(c);
        std::string err;
        if (!e_.open(c, &err)) throw std::runtime_error("alia_engine: " + err);
    }

    PyEngine(const std::string& title, const std::string& app_id, std::pair<int, int> size,
             std::pair<int, int> internal, int rotate, bool headless, bool vsync) {
        runtime::Config c;
        c.title = title;
        c.app_id = app_id;
        c.width = size.first;
        c.height = size.second;
        c.internal_w = internal.first;
        c.internal_h = internal.second;
        c.rotation = rotate;
        c.headless = headless;
        c.vsync = vsync;
        platform_rules(c);
        std::string err;
        if (!e_.open(c, &err)) throw std::runtime_error("alia_engine: " + err);
    }

    runtime::Engine& get() {
        if (!e_.is_open()) throw std::runtime_error("alia_engine: the engine is closed");
        return e_;
    }

    uint32_t create_material(const render::Material& m) {
        std::string err;
        uint32_t id = get().create_material(m, &err);
        if (!id) throw nb::value_error(err.c_str());
        return id;
    }

    uint32_t create_mesh(const Mesh& m) {
        std::string err;
        uint32_t id = get().create_mesh(m.desc(), &err);
        if (!id) throw nb::value_error(err.c_str());
        return id;
    }

    void update_mesh(uint32_t id, const Mesh& m) {
        std::string err;
        if (!get().update_mesh(id, m.desc(), &err)) throw nb::value_error(err.c_str());
    }

    runtime::Engine e_;
};

// A Python object with init / fixed_update / render / shutdown (init and shutdown optional).
class PyGame final : public runtime::Game {
public:
    PyGame(nb::object game, nb::object engine) : g_(std::move(game)), e_(std::move(engine)) {}
    void init(runtime::Engine&) override { call("init"); }
    void fixed_update(runtime::Engine&, double dt) override { g_.attr("fixed_update")(e_, dt); }
    void render(runtime::Engine&, double alpha) override { g_.attr("render")(e_, alpha); }
    void shutdown(runtime::Engine&) override { call("shutdown"); }

private:
    void call(const char* name) {
        if (nb::hasattr(g_, name)) g_.attr(name)(e_);
    }
    nb::object g_, e_;
};

// World handles (docs/api.md §3): a Python object holds the engine object (keeps it alive) and an
// entity id; using a destroyed one raises.
struct PyNode {
    nb::object engine_obj;
    world::Entity entity;

    world::World& w() const {
        PyEngine& e = nb::cast<PyEngine&>(engine_obj);
        world::World& wd = e.get().world();
        if (!wd.valid(entity)) throw std::runtime_error("alia_engine: this node was destroyed");
        return wd;
    }
    world::TransformComponent& t() const { return w().transform(entity); }  // to change (it counts as moved)
    const world::TransformComponent& ct() const { return w().read_transform(entity); }  // to read
    world::MeshRendererComponent& r() const { return w().renderer(entity); }
};

struct PyCamera : PyNode {};

struct PyRigNode : PyNode {
    world::AnimatorComponent& a() const {
        world::AnimatorComponent* an = w().animator(entity);
        if (!an) throw std::runtime_error("alia_engine: not a rig");
        return *an;
    }
};

struct PyAnimator {
    PyRigNode node;
};

int bone_index(const asset::RigData& rig, nb::handle which) {
    if (nb::isinstance<nb::str>(which)) {
        std::string name = nb::cast<std::string>(which);
        for (size_t i = 0; i < rig.bones.size(); i++)
            if (rig.bones[i].name == name) return int(i);
        throw nb::value_error(("alia_engine: no bone " + name).c_str());
    }
    int i = nb::cast<int>(which);
    if (i < 0 || i >= int(rig.bones.size())) throw nb::value_error("alia_engine: no such bone");
    return i;
}

struct PyIk {  // one IK constraint on a rig (docs/api.md §4.1)
    PyRigNode node;
    int id;
    world::IkConstraint& c() const {
        for (auto& k : node.a().ik)
            if (k.id == id) return k;
        throw std::runtime_error("alia_engine: this constraint was removed");
    }
};

// A target: a node (followed) or a point.
void set_target(world::IkConstraint& c, nb::handle target) {
    if (nb::isinstance<PyNode>(target)) {
        c.target = nb::cast<PyNode&>(target).entity;
        return;
    }
    auto p = nb::cast<std::array<float, 3>>(target);
    c.target = entt::null;
    c.point = {p[0], p[1], p[2]};
}

struct PyRig {
    nb::object engine_obj;
    uint32_t id;
    const asset::RigData& data() const { return *nb::cast<PyEngine&>(engine_obj).get().world().rig(id); }
    int anim_index(nb::handle anim) const {
        const auto& anims = data().anims;
        if (nb::isinstance<nb::str>(anim)) {
            std::string name = nb::cast<std::string>(anim);
            for (size_t i = 0; i < anims.size(); i++)
                if (anims[i].name == name) return int(i);
            throw nb::value_error(("alia_engine: no animation " + name).c_str());
        }
        int i = nb::cast<int>(anim);
        if (i < 0 || i >= int(anims.size())) throw nb::value_error("alia_engine: no such animation");
        return i;
    }
};

nb::dict event_dict(const asset::RigData& rig, int anim, int index) {
    const asset::RigEventData& ev = rig.anims[size_t(anim)].events[size_t(index)];
    nb::dict d;
    d["type"] = ev.type;
    d["phase"] = ev.phase;
    d["anim"] = rig.anims[size_t(anim)].name;
    for (auto& [k, v] : ev.strings) d[k.c_str()] = v;
    for (auto& [k, v] : ev.numbers) d[k.c_str()] = v;
    return d;
}

void for_subtree(world::World& w, world::Entity e, const std::function<void(world::Entity)>& f) {
    f(e);
    for (world::Entity c : w.registry().get<world::HierarchyComponent>(e).children) for_subtree(w, c, f);
}

struct PyWorld {
    nb::object engine_obj;
    world::World& w() const { return nb::cast<PyEngine&>(engine_obj).get().world(); }
};

glm::vec3 vec3_of(nb::handle v, const char* what) {
    if (nb::isinstance<nb::float_>(v) || nb::isinstance<nb::int_>(v)) {
        float f = nb::cast<float>(v);
        return glm::vec3(f);
    }
    auto a = nb::cast<std::array<float, 3>>(v);
    (void)what;
    return {a[0], a[1], a[2]};
}

std::tuple<float, float, float> tuple3(const glm::vec3& v) { return {v.x, v.y, v.z}; }

// Particles (docs/api.md §6): a template made by Engine.particles(), emitters are nodes.
struct PyParticles {
    nb::object engine_obj;
    uint32_t id;
};

struct PyEmitter : PyNode {
    world::EmitterComponent& em() const {
        world::EmitterComponent* e = w().emitter(entity);
        if (!e) throw std::runtime_error("alia_engine: not an emitter");
        return *e;
    }
};

world::Range range_of(nb::handle v) {  // a number, or (lo, hi)
    if (nb::isinstance<nb::float_>(v) || nb::isinstance<nb::int_>(v)) {
        float f = nb::cast<float>(v);
        return {f, f};
    }
    auto p = nb::cast<std::pair<float, float>>(v);
    return {p.first, p.second};
}

std::vector<world::Key> keys_of(nb::handle v) {  // [(t, value), ...]
    std::vector<world::Key> out;
    if (v.is_none()) return out;
    for (auto [t, value] : nb::cast<std::vector<std::pair<float, float>>>(v)) out.push_back({t, value});
    return out;
}

// Input actions (docs/api.md §7): button names as ae exports them, for bindings() / load().
constexpr std::pair<const char*, uint32_t> kButtonNames[] = {
    {"SOUTH", platform::kSouth}, {"EAST", platform::kEast}, {"WEST", platform::kWest}, {"NORTH", platform::kNorth},
    {"L1", platform::kL1}, {"R1", platform::kR1}, {"L2", platform::kL2}, {"R2", platform::kR2},
    {"L3", platform::kL3}, {"R3", platform::kR3}, {"SELECT", platform::kSelect}, {"START", platform::kStart},
    {"UP", platform::kUp}, {"DOWN", platform::kDown}, {"LEFT", platform::kLeft}, {"RIGHT", platform::kRight}};

uint32_t button_of(nb::handle b) {  // ae.SOUTH (a number) or "SOUTH"
    if (nb::isinstance<nb::str>(b)) {
        std::string n = nb::cast<std::string>(b);
        for (auto& [name, bit] : kButtonNames)
            if (n == name) return bit;
        throw nb::value_error(("alia_engine: no button " + n).c_str());
    }
    return nb::cast<uint32_t>(b);
}

struct PyActions {
    nb::object engine_obj;
    runtime::ActionMap& map() const { return nb::cast<PyEngine&>(engine_obj).get().actions(); }
    const platform::InputState& in() const { return nb::cast<PyEngine&>(engine_obj).get().input(); }
};

[[noreturn]] void raise_errno(int r, const std::string& what) {
    PyErr_SetObject(PyExc_OSError, nb::make_tuple(-r, std::string(std::strerror(-r)) + ": " + what).ptr());
    throw nb::python_error();
}

template <class E>
E choice(const std::string& name, std::initializer_list<std::pair<const char*, E>> options, const char* what) {
    for (auto& [n, e] : options)
        if (name == n) return e;
    throw nb::value_error(("alia_engine: no " + std::string(what) + " " + name).c_str());
}

// Sound (docs/api.md §7).
struct PyAudio {
    nb::object engine_obj;
    runtime::Engine& e() const { return nb::cast<PyEngine&>(engine_obj).get(); }
};
render::Billboard billboard_of(const std::string& v) {
    if (v == "none") return render::Billboard::None;
    if (v == "upright") return render::Billboard::Upright;
    if (v == "full") return render::Billboard::Full;
    throw nb::value_error(("alia_engine: billboard 'none', 'upright' or 'full', not " + v).c_str());
}
const char* billboard_name(render::Billboard b) {
    return b == render::Billboard::Upright ? "upright" : b == render::Billboard::Full ? "full" : "none";
}
std::array<float, 4> uv_rect_of(nb::handle v) {  // None: the material's
    if (v.is_none()) return {0, 0, 0, 0};
    auto r = nb::cast<std::array<float, 4>>(v);
    if (r[2] == r[0]) throw nb::value_error("alia_engine: uv_rect (u0, v0, u1, v1) with u1 != u0, or None");
    return r;
}
nb::object uv_rect_obj(const std::array<float, 4>& r) {
    if (r[2] == r[0]) return nb::none();
    return nb::make_tuple(r[0], r[1], r[2], r[3]);
}

struct PyMotion {
    nb::object engine_obj;
    runtime::Motion& m() const { return nb::cast<PyEngine&>(engine_obj).get().motion(); }
};
nb::tuple vec3(const std::array<float, 3>& v) { return nb::make_tuple(v[0], v[1], v[2]); }
struct PyLens {
    nb::object engine_obj;
    runtime::Engine& e() const { return nb::cast<PyEngine&>(engine_obj).get(); }
    runtime::Lens& c() const { return e().lens(); }
};
struct PyTexture {
    nb::object engine_obj;
    uint32_t id;
    runtime::Engine& e() const { return nb::cast<PyEngine&>(engine_obj).get(); }
    const runtime::Engine::TextureInfo* info() const { return e().texture_info(id); }
};

std::vector<uint8_t> image_source(nb::handle source) {
    if (nb::isinstance<nb::bytes>(source)) {
        auto b = nb::cast<nb::bytes>(source);
        const auto* p = reinterpret_cast<const uint8_t*>(b.data());
        return {p, p + b.size()};
    }
    std::vector<uint8_t> out;
    std::string err;
    if (!runtime::Engine::read_content(nb::cast<std::string>(source), &out, &err)) throw std::runtime_error("alia_engine: " + err);
    return out;
}

bool linear_filter(const std::string& f) {
    if (f != "nearest" && f != "linear") throw nb::value_error("filter: 'nearest' or 'linear'");
    return f == "linear";
}

bool repeat_wrap(const std::string& w) {
    if (w != "clamp" && w != "repeat") throw nb::value_error("wrap: 'clamp' or 'repeat'");
    return w == "repeat";
}

// A palette colour from Python (a material's palette_index, a tint): 0..31, or None for the mesh's own colours.
uint8_t colour_of(std::optional<int> v, const char* what) {
    if (!v) return render::kMeshColours;
    if (*v < 0 || *v > 31) throw nb::value_error((std::string(what) + ": a palette index 0..31, or None").c_str());
    return uint8_t(*v);
}
nb::object colour_out(uint8_t v) { return v == render::kMeshColours ? nb::none() : nb::object(nb::int_(v)); }

// A material's texture: a Texture, its id, or None (0: magenta, "missing").
uint32_t texture_id(nb::handle t) {
    if (t.is_none()) return 0;
    if (nb::isinstance<PyTexture>(t)) return nb::cast<PyTexture&>(t).id;
    return nb::cast<uint32_t>(t);
}

// What load_assets gives: plain dicts by name (docs/textures.md §4).
struct PyAssets {
    nb::dict meshes, materials, textures, rigs;
};

runtime::Engine::TextureOptions texture_options(const std::string& filter, const std::string& wrap, bool mipmaps) {
    return {linear_filter(filter), repeat_wrap(wrap), mipmaps};
}

struct PyPhoto {
    nb::object engine_obj;
    uint32_t id;
    const runtime::Lens::Photo* p() const { return nb::cast<PyEngine&>(engine_obj).get().photo(id); }
};
struct PySound {
    nb::object engine_obj;
    uint32_t id;
};
struct PyVoice {
    nb::object engine_obj;
    uint32_t id;
    audio::Mixer& m() const { return nb::cast<PyEngine&>(engine_obj).get().mixer(); }
};

audio::PlayParams play_params(float volume, float pan, float pitch, bool loop, double loop_start, double end, float fade_in,
                              const std::string& bus) {
    audio::PlayParams p;
    p.volume = volume, p.pan = pan, p.pitch = pitch, p.loop = loop, p.loop_start = loop_start, p.end = end, p.fade_in = fade_in;
    p.bus = choice<audio::Bus>(bus, {{"effects", audio::Bus::Effects}, {"music", audio::Bus::Music}}, "bus");
    return p;
}

}  // namespace

NB_MODULE(alia_engine, m) {
    m.doc() = "Alia Pad engine: window and input, a handheld 3D pipeline (palette meshes, banded fog, HUD).";
    m.attr("__version__") = ALIA_VERSION;  // CMakeLists.txt project(VERSION)

    // Positional buttons (platform/input.hpp). Alia Pad labels: A = EAST, B = SOUTH, X = NORTH, Y = WEST.
    m.attr("SOUTH") = uint32_t(platform::kSouth);
    m.attr("EAST") = uint32_t(platform::kEast);
    m.attr("WEST") = uint32_t(platform::kWest);
    m.attr("NORTH") = uint32_t(platform::kNorth);
    m.attr("L1") = uint32_t(platform::kL1);
    m.attr("R1") = uint32_t(platform::kR1);
    m.attr("L2") = uint32_t(platform::kL2);
    m.attr("R2") = uint32_t(platform::kR2);
    m.attr("L3") = uint32_t(platform::kL3);
    m.attr("R3") = uint32_t(platform::kR3);
    m.attr("SELECT") = uint32_t(platform::kSelect);
    m.attr("START") = uint32_t(platform::kStart);
    m.attr("UP") = uint32_t(platform::kUp);
    m.attr("DOWN") = uint32_t(platform::kDown);
    m.attr("LEFT") = uint32_t(platform::kLeft);
    m.attr("RIGHT") = uint32_t(platform::kRight);

    nb::enum_<render::Light>(m, "Light")
        .value("SUN", render::Light::Sun)
        .value("CHARACTER", render::Light::Character)
        .value("UNLIT", render::Light::Unlit)
        .value("MATERIAL", render::Light::Material);
    nb::enum_<render::Shading>(m, "Shading")
        .value("FLAT", render::Shading::Flat)
        .value("SMOOTH", render::Shading::Smooth)
        .value("UNLIT", render::Shading::Unlit);
    nb::enum_<render::ColorSource>(m, "ColorSource")
        .value("PALETTE", render::ColorSource::Palette)
        .value("VERTEX", render::ColorSource::Vertex)
        .value("TEXTURE", render::ColorSource::Texture);
    nb::enum_<render::AlphaMode>(m, "AlphaMode")
        .value("OPAQUE", render::AlphaMode::Opaque)
        .value("BLEND", render::AlphaMode::Blend)
        .value("CUTOUT", render::AlphaMode::Cutout)
        .value("ADD", render::AlphaMode::Add);

    nb::class_<render::Material>(m, "Material",
                                 "The handheld shading model (docs/api.md §2). shading, color and palette_index are "
                                 "baked into a mesh when it is built; the rest applies at every draw.")
        .def(
            "__init__",
            [](render::Material* self, render::Shading shading, render::ColorSource color, std::optional<int> palette_index,
               render::Light light, float ambient, float diffuse, float emissive, render::AlphaMode alpha_mode,
               float opacity, bool double_sided, bool fog, bool ground_fog, nb::handle texture,
               std::array<float, 4> uv_rect, float depth_offset) {
                new (self) render::Material{shading, color,      colour_of(palette_index, "palette_index"), light,        ambient, diffuse,
                                            emissive, alpha_mode, opacity,      double_sided, fog,     ground_fog,
                                            texture_id(texture), uv_rect, depth_offset};
            },
            "shading"_a = render::Shading::Flat, "color"_a = render::ColorSource::Palette, "palette_index"_a = nb::none(),
            "light"_a = render::Light::Sun, "ambient"_a = -1.0f, "diffuse"_a = -1.0f, "emissive"_a = 0.0f,
            "alpha_mode"_a = render::AlphaMode::Opaque, "opacity"_a = 1.0f, "double_sided"_a = false, "fog"_a = true,
            "ground_fog"_a = true, "texture"_a = nb::none(),
            "uv_rect"_a = std::array<float, 4>{0, 0, 1, 1}, "depth_offset"_a = 0.0f)
        .def_rw("shading", &render::Material::shading)
        .def_rw("color", &render::Material::color)
        .def_prop_rw("palette_index", [](render::Material& m) { return colour_out(m.palette_index); },
                     [](render::Material& m, std::optional<int> v) { m.palette_index = colour_of(v, "palette_index"); },
                     "0..31: the whole part in this colour (0 is black); None: the mesh's own colours.")
        .def_rw("light", &render::Material::light)
        .def_rw("ambient", &render::Material::ambient)
        .def_rw("diffuse", &render::Material::diffuse)
        .def_rw("emissive", &render::Material::emissive)
        .def_rw("alpha_mode", &render::Material::alpha_mode)
        .def_rw("opacity", &render::Material::opacity)
        .def_rw("double_sided", &render::Material::double_sided)
        .def_rw("fog", &render::Material::fog)
        .def_rw("ground_fog", &render::Material::ground_fog)
        .def_rw("depth_offset", &render::Material::depth_offset,
                "Metres towards the eye along each vertex's line of sight: the same place on the screen, only nearer "
                "for the depth test (a glow sprite in front of its lamp).")
        .def_prop_rw(
            "texture", [](render::Material& mat) { return mat.texture; },
            [](render::Material& mat, nb::handle t) { mat.texture = texture_id(t); },
            "color=TEXTURE: a Texture (e.load_texture, e.lens.texture; docs/textures.md). None, still loading or "
            "destroyed: magenta (the 'missing texture' colour); the lens's before its first frame: black. "
            "update_material() changes it for meshes already built.")
        .def_rw("uv_rect", &render::Material::uv_rect,
                "(u0, v0, u1, v1): the part of the texture the mesh's uv 0..1 covers (top-left origin), e.g. one frame "
                "of a sprite sheet; update_material switches it, nothing is uploaded.");

    nb::class_<platform::InputState>(m, "Input")
        .def_ro("gamepad", &platform::InputState::gamepad)
        .def_ro("held", &platform::InputState::held)
        .def_ro("pressed", &platform::InputState::pressed)
        .def_ro("lx", &platform::InputState::lx)
        .def_ro("ly", &platform::InputState::ly)
        .def_ro("rx", &platform::InputState::rx)
        .def_ro("ry", &platform::InputState::ry)
        .def_ro("lt", &platform::InputState::lt)
        .def_ro("rt", &platform::InputState::rt);

    nb::class_<render::DirLight>(m, "DirLight")
        .def_rw("travel", &render::DirLight::travel)
        .def_rw("ambient", &render::DirLight::ambient)
        .def_rw("diffuse", &render::DirLight::diffuse);

    // Arrays come back as copies: assign whole tuples (f.eye = (x, y, z)), not elements.
    nb::class_<render::FrameDesc>(m, "Frame")
        .def_rw("eye", &render::FrameDesc::eye)
        .def_rw("yaw", &render::FrameDesc::yaw)
        .def_rw("pitch", &render::FrameDesc::pitch)
        .def_rw("fov_x", &render::FrameDesc::fov_x)
        .def_rw("near", &render::FrameDesc::near_plane)
        .def_rw("far", &render::FrameDesc::far_plane)
        .def_rw("sky_top", &render::FrameDesc::sky_top)
        .def_rw("sky_horizon", &render::FrameDesc::sky_horizon)
        .def_rw("sky_span", &render::FrameDesc::sky_span)
        .def_rw("fog_color", &render::FrameDesc::fog_color)
        .def_rw("fog_near", &render::FrameDesc::fog_near)
        .def_rw("fog_full", &render::FrameDesc::fog_full)
        .def_rw("fog_steps", &render::FrameDesc::fog_steps)
        .def_rw("ground_fog", &render::FrameDesc::ground_fog)
        .def_rw("ground_top", &render::FrameDesc::ground_top)
        .def_rw("ground_ramp", &render::FrameDesc::ground_ramp)
        .def_rw("sun", &render::FrameDesc::sun)
        .def_rw("character", &render::FrameDesc::character)
        .def_rw("overlay", &render::FrameDesc::overlay)
        .def_prop_rw(
            "lens_background",
            [](render::FrameDesc& f) {
                return f.lens_background == render::LensBackground::Cover ? "cover"
                       : f.lens_background == render::LensBackground::Fit ? "fit" : "off";
            },
            [](render::FrameDesc& f, const std::string& v) {
                f.lens_background = choice<render::LensBackground>(
                    v, {{"off", render::LensBackground::Off}, {"cover", render::LensBackground::Cover},
                        {"fit", render::LensBackground::Fit}}, "lens_background");
            },
            "The camera's image instead of the sky (Engine.lens): 'cover' fills the scene and crops, 'fit' shows "
            "all of it with black bars, 'off'. Black until there is an image.");

    nb::class_<Mesh>(m, "Mesh",
                     "Geometry: positions (float32 xyz), indices (uint16 triangles, CCW front faces), the colours "
                     "materials can use (tri_palette: uint8 per triangle; vertex_rgb: 3 x uint8 per vertex) and "
                     "submeshes [(first_tri, tri_count, material id)]. Without submeshes: one part with the "
                     "default material (tri_palette -> flat palette colours, else smooth vertex colours). uv: float32 "
                     "u, v per vertex for textured materials (0, 0: the image's top-left corner; docs/textures.md).")
        .def(
            "__init__",
            [](Mesh* self, nb::bytes positions, nb::bytes indices, std::optional<nb::bytes> tri_palette,
               std::optional<nb::bytes> vertex_rgb, bool double_sided,
               const std::vector<std::tuple<uint32_t, uint32_t, uint32_t>>& submeshes, std::optional<nb::bytes> uv) {
                new (self) Mesh{positions, indices, tri_palette, vertex_rgb, double_sided, {}, uv};
                for (auto [first, count, material] : submeshes) self->submeshes.push_back({first, count, material});
            },
            "positions"_a, "indices"_a, "tri_palette"_a = nb::none(), "vertex_rgb"_a = nb::none(),
            "double_sided"_a = false, "submeshes"_a = std::vector<std::tuple<uint32_t, uint32_t, uint32_t>>{},
            "uv"_a = nb::none());

    m.def(
        "run",
        [](nb::object game, std::optional<std::vector<std::string>> argv, const std::string& title, double fixed_hz,
           const std::string& app_id) {
            runtime::RunOptions o = runtime::options_from_environment(title, app_id);
            o.fixed_hz = fixed_hz;
            if (argv) {
                std::vector<std::string> args = *argv;
                std::string err;
                if (!runtime::apply_flags(o, args, &err)) throw nb::value_error(err.c_str());
            }
            if (o.input_log) setenv("ALIA_INPUT_LOG", "1", 1);  // read when the window opens
            nb::object engine = nb::cast(new PyEngine(o.engine), nb::rv_policy::take_ownership);
            PyGame adapter(game, engine);
            runtime::run_open(nb::cast<PyEngine&>(engine).e_, adapter, o);
            nb::cast<PyEngine&>(engine).e_.close();
        },
        "game"_a, "argv"_a = nb::none(), "title"_a = "alia-engine", "fixed_hz"_a = 60.0, "app_id"_a = "pad.alia.engine",
        "Run a game: an object with init(engine), fixed_update(engine, dt), render(engine, alpha) and "
        "shutdown(engine). The runtime owns the loop and the display (architecture §2.1); argv: the "
        "common flags (--headless, --frames N, --screenshot PATH, --stats, --input-log, --size, --render, "
        "--rotate) are taken from it, anything else is the game's.");

    m.def(
        "encode_etc2",
        [](int width, int height, const nb::bytes& rgba, std::optional<bool> alpha, bool mipmaps) {
            if (width <= 0 || height <= 0 || width > 4096 || height > 4096 || rgba.size() != size_t(width) * height * 4)
                throw nb::value_error("encode_etc2: width, height 1..4096 and width * height * 4 bytes of RGBA");
            const auto* px = reinterpret_cast<const uint8_t*>(rgba.data());
            const bool a = alpha ? *alpha : asset::has_alpha(width, height, px);
            std::vector<std::vector<uint8_t>> levels;
            {
                nb::gil_scoped_release unlocked;
                levels = asset::encode_etc2(width, height, px, a ? asset::Etc2::Rgba : asset::Etc2::Rgb, mipmaps);
            }
            nb::list out;
            for (auto& l : levels) out.append(nb::bytes(reinterpret_cast<const char*>(l.data()), l.size()));
            return nb::make_tuple(a ? "etc2a" : "etc2", out);
        },
        "width"_a, "height"_a, "rgba"_a, "alpha"_a = nb::none(), "mipmaps"_a = false,
        "ETC2-compress an image (docs/textures.md T3c; the pack tools call it): -> (format, [level bytes]). format "
        "'etc2' (RGB, 8 bytes a 4x4 block) or 'etc2a' (RGBA, 16): alpha None picks by whether any pixel is less than "
        "opaque. Levels: the image, then with mipmaps each half down to 1x1, stored bottom row first (GL's order).");
    m.def(
        "decode_image",
        [](const nb::bytes& data) {
            Image img;
            std::string error;
            bool ok;
            {
                nb::gil_scoped_release unlocked;
                ok = decode_image(reinterpret_cast<const uint8_t*>(data.data()), data.size(), &img, &error);
            }
            if (!ok) throw nb::value_error(("decode_image: " + error).c_str());
            return nb::make_tuple(img.width, img.height,
                                  nb::bytes(reinterpret_cast<const char*>(img.rgba.data()), img.rgba.size()));
        },
        "data"_a,
        "A PNG or JPEG file's bytes -> (width, height, rgba): RGBA8, top row first, with the decoder the engine "
        "loads textures with (the import tools use it for JPEG; docs/import.md).");
    m.def(
        "shrink_image",
        [](int width, int height, const nb::bytes& rgba, int max_side) {
            if (width <= 0 || height <= 0 || max_side <= 0 || rgba.size() != size_t(width) * height * 4)
                throw nb::value_error("shrink_image: width, height, max_side > 0 and width * height * 4 bytes of RGBA");
            Image img{width, height, {}}, out;
            img.rgba.assign(reinterpret_cast<const uint8_t*>(rgba.data()),
                            reinterpret_cast<const uint8_t*>(rgba.data()) + rgba.size());
            {
                nb::gil_scoped_release unlocked;
                out = shrink(img, max_side);
            }
            return nb::make_tuple(out.width, out.height,
                                  nb::bytes(reinterpret_cast<const char*>(out.rgba.data()), out.rgba.size()));
        },
        "width"_a, "height"_a, "rgba"_a, "max_side"_a,
        "An image scaled down so its longer side is at most max_side, by averaging (a box filter: what the engine "
        "does to textures over max_size) -> (width, height, rgba); smaller images come back as they are.");
    m.def("strip_runtime_flags",
          [](std::vector<std::string> args) {
              runtime::RunOptions o;
              std::string err;
              if (!runtime::apply_flags(o, args, &err)) throw nb::value_error(err.c_str());
              return args;
          },
          "args"_a, "The arguments that are left for the game once the runtime's common flags are taken out.");

    // ---- the world (docs/api.md §3) ----
    auto ypr = [](PyNode& n) {
        float y, p, r;
        world::to_ypr(n.ct().rotation, &y, &p, &r);
        return std::array<float, 3>{y, p, r};
    };
    nb::class_<PyNode>(m, "Node",
                       "A persistent object in the world: create with world.spawn(), change what changes, "
                       "destroy() when done. Positions are relative to the parent.")
        .def_prop_rw("position", [](PyNode& n) { return tuple3(n.ct().position); },
                     [](PyNode& n, std::array<float, 3> v) { n.t().position = {v[0], v[1], v[2]}; })
        .def_prop_rw("rotation",
                     [](PyNode& n) {
                         const glm::quat& q = n.ct().rotation;
                         return std::tuple<float, float, float, float>{q.x, q.y, q.z, q.w};
                     },
                     [](PyNode& n, std::array<float, 4> q) { n.t().rotation = glm::normalize(glm::quat(q[3], q[0], q[1], q[2])); },
                     "Quaternion (x, y, z, w).")
        .def_prop_rw("yaw", [ypr](PyNode& n) { return ypr(n)[0]; },
                     [ypr](PyNode& n, float v) {
                         auto a = ypr(n);
                         n.t().rotation = world::from_ypr(v, a[1], a[2]);
                     },
                     "About +Y (radians); yaw 0 faces +Z.")
        .def_prop_rw("pitch", [ypr](PyNode& n) { return ypr(n)[1]; },
                     [ypr](PyNode& n, float v) {
                         auto a = ypr(n);
                         n.t().rotation = world::from_ypr(a[0], v, a[2]);
                     },
                     "About +X after the yaw; positive tips the +Z nose down (like Megalith's objects).")
        .def_prop_rw("roll", [ypr](PyNode& n) { return ypr(n)[2]; },
                     [ypr](PyNode& n, float v) {
                         auto a = ypr(n);
                         n.t().rotation = world::from_ypr(a[0], a[1], v);
                     })
        .def("set_rotation", [](PyNode& n, float yaw, float pitch, float roll) { n.t().rotation = world::from_ypr(yaw, pitch, roll); },
             "yaw"_a, "pitch"_a = 0.0f, "roll"_a = 0.0f, "Ry(yaw) * Rx(pitch) * Rz(roll) in one go.")
        .def_prop_rw("scale", [](PyNode& n) { return tuple3(n.ct().scale); },
                     [](PyNode& n, nb::object v) { n.t().scale = vec3_of(v, "scale"); }, "A number or (x, y, z).")
        .def_prop_rw("mesh", [](PyNode& n) { return n.r().mesh; }, [](PyNode& n, uint32_t v) { n.r().mesh = v; })
        .def_prop_rw("visible", [](PyNode& n) { return n.r().visible; }, [](PyNode& n, bool v) { n.r().visible = v; })
        .def_prop_rw("tint", [](PyNode& n) { return colour_out(n.r().tint); },
                     [](PyNode& n, std::optional<int> v) { n.r().tint = colour_of(v, "tint"); },
                     "A palette index (0..31) replacing the mesh's palette colours; None keeps them.")
        .def_prop_rw("fade", [](PyNode& n) { return n.r().fade; }, [](PyNode& n, float v) { n.r().fade = v; })
        .def_prop_rw("light", [](PyNode& n) { return n.r().light; }, [](PyNode& n, render::Light v) { n.r().light = v; })
        .def_prop_rw("ground_fog", [](PyNode& n) { return n.r().ground_fog; },
                     [](PyNode& n, bool v) { n.r().ground_fog = v; })
        .def_prop_rw("billboard", [](PyNode& n) { return billboard_name(n.r().billboard); },
                     [](PyNode& n, const std::string& v) { n.r().billboard = billboard_of(v); },
                     "'none'; 'upright': turns about +Y to face the camera (HD-2D sprites); 'full': faces the view, "
                     "turned in it by roll. The mesh's +Z faces the camera, +X is screen-right (kit.sprite).")
        .def_prop_rw("uv_rect", [](PyNode& n) { return uv_rect_obj(n.r().uv_rect); },
                     [](PyNode& n, nb::handle v) { n.r().uv_rect = uv_rect_of(v); }, nb::arg("uv_rect").none(),
                     "This node's part of its textured materials' texture, (u0, v0, u1, v1), instead of the "
                     "material's uv_rect: a sprite's frame (Texture.regions[...]). None: the material's.")
        .def_prop_rw("name", [](PyNode& n) { return n.w().tag(n.entity).name; },
                     [](PyNode& n, std::string v) { n.w().tag(n.entity).name = std::move(v); })
        .def_prop_rw(
            "parent",
            [](PyNode& n) -> nb::object {
                world::Entity p = n.w().parent(n.entity);
                if (p == entt::null) return nb::none();
                return nb::cast(PyNode{n.engine_obj, p});
            },
            [](PyNode& n, std::optional<PyNode*> p) {
                world::Entity pe = p && *p ? (*p)->entity : world::Entity(entt::null);
                if (!n.w().set_parent(n.entity, pe)) throw nb::value_error("alia_engine: that parent would make a cycle");
            },
            nb::arg("parent").none(), "Another node, or None (keeps the local transform: see set_parent).")
        .def(
            "set_parent",
            [](PyNode& n, std::optional<PyNode*> p, bool keep_world) {
                world::Entity pe = p && *p ? (*p)->entity : world::Entity(entt::null);
                if (!n.w().set_parent(n.entity, pe, keep_world))
                    throw nb::value_error("alia_engine: that parent would make a cycle");
            },
            nb::arg("parent").none(), "keep_world"_a = false,
            "Attach to another node (or None: the world root). keep_world: stay where it is in the world (and "
            "keep interpolating); otherwise keep the local transform and move with the new parent.")
        .def_prop_rw("active", [](PyNode& n) { return n.w().active(n.entity); },
                     [](PyNode& n, bool v) { n.w().set_active(n.entity, v); },
                     "Its own flag. Off: it and its children leave the world (not drawn, animators frozen, "
                     "colliders off); children keep their own flags.")
        .def_prop_ro("active_in_hierarchy", [](PyNode& n) { return n.w().active_in_hierarchy(n.entity); },
                     "In the world: it and every ancestor are active.")
        .def_prop_ro("world_position", [](PyNode& n) {
            glm::mat4 m = n.w().world_matrix(n.entity);
            return tuple3(glm::vec3(m[3]));
        })
        .def_prop_ro("alive", [](PyNode& n) { return nb::cast<PyEngine&>(n.engine_obj).get().world().valid(n.entity); })
        .def_prop_rw(
            "collider",
            [](PyNode& n) -> nb::object {
                auto* c = n.w().registry().try_get<world::ColliderComponent>(n.entity);
                return c ? nb::cast(*c) : nb::none();
            },
            [](PyNode& n, std::optional<world::ColliderComponent> c) {
                if (c) n.w().registry().emplace_or_replace<world::ColliderComponent>(n.entity, *c);
                else n.w().registry().remove<world::ColliderComponent>(n.entity);
            },
            nb::arg("collider").none(), "ae.sphere(...) / ae.capsule(...) in the node's frame, or None (a copy when read).")
        .def_prop_rw(
            "collider_enabled",
            [](PyNode& n) {
                auto* c = n.w().registry().try_get<world::ColliderComponent>(n.entity);
                return c && c->enabled;
            },
            [](PyNode& n, bool v) {
                if (auto* c = n.w().registry().try_get<world::ColliderComponent>(n.entity)) c->enabled = v;
            })
        .def("teleport", [](PyNode& n) { for_subtree(n.w(), n.entity, [&](world::Entity e) { n.w().teleport(e); }); },
             "Don't blend from the previous step's transform, for it and its descendants (after a jump, so "
             "it doesn't slide there).")
        .def(
            "set_subtree",
            [](PyNode& n, nb::object tint, std::optional<float> fade, std::optional<render::Light> light,
               std::optional<bool> visible, std::optional<bool> ground_fog) {
                world::World& w = n.w();
                const bool set_tint = !tint.is(nb::ellipsis());  // ...: left as it is; None: the meshes' own colours
                const uint8_t t = set_tint ? colour_of(tint.is_none() ? std::nullopt : std::optional<int>(nb::cast<int>(tint)), "tint") : 0;
                for_subtree(w, n.entity, [&](world::Entity e) {
                    if (!w.has_renderer(e)) return;
                    auto& r = w.renderer(e);
                    if (set_tint) r.tint = t;
                    if (fade) r.fade = *fade;
                    if (light) r.light = *light;
                    if (visible) r.visible = *visible;
                    if (ground_fog) r.ground_fog = *ground_fog;
                });
            },
            "tint"_a.none() = nb::ellipsis(), "fade"_a = nb::none(), "light"_a = nb::none(), "visible"_a = nb::none(),
            "ground_fog"_a = nb::none(),
            "Set these on it and every descendant that draws (a whole rig: fade, light ...); the ones not given stay. "
            "tint=None takes the tints off.")
        .def("destroy", [](PyNode& n) { n.w().destroy(n.entity); }, "Remove it and its children.")
        .def("__eq__", [](PyNode& a, PyNode& b) { return a.entity == b.entity; })
        .def("__hash__", [](PyNode& n) { return uint32_t(entt::to_integral(n.entity)); });

    nb::class_<PyCamera, PyNode>(m, "Camera",
                                 "The world's camera: a node (so it can have a parent). Once the game touches "
                                 "world.camera it drives the frame's eye, yaw, pitch, fov_x, near and far.")
        .def_prop_rw("yaw", [ypr](PyCamera& c) { return ypr(c)[0]; },
                     [ypr](PyCamera& c, float v) { c.t().rotation = world::from_ypr(v, ypr(c)[1], 0); },
                     "yaw 0 faces +Z.")
        .def_prop_rw("pitch", [ypr](PyCamera& c) { return -ypr(c)[1]; },
                     [ypr](PyCamera& c, float v) { c.t().rotation = world::from_ypr(ypr(c)[0], -v, 0); },
                     "Positive looks up (like the frame's pitch).")
        .def_prop_rw("fov_x", [](PyCamera& c) { return c.w().registry().get<world::CameraComponent>(c.entity).fov_x; },
                     [](PyCamera& c, float v) { c.w().registry().get<world::CameraComponent>(c.entity).fov_x = v; })
        .def_prop_rw("near", [](PyCamera& c) { return c.w().registry().get<world::CameraComponent>(c.entity).near_plane; },
                     [](PyCamera& c, float v) { c.w().registry().get<world::CameraComponent>(c.entity).near_plane = v; })
        .def_prop_rw("far", [](PyCamera& c) { return c.w().registry().get<world::CameraComponent>(c.entity).far_plane; },
                     [](PyCamera& c, float v) { c.w().registry().get<world::CameraComponent>(c.entity).far_plane = v; });

    // ---- collision (docs/api.md §5) ----
    nb::enum_<world::ColliderComponent::Shape>(m, "Shape")
        .value("SPHERE", world::ColliderComponent::Sphere)
        .value("CAPSULE", world::ColliderComponent::Capsule);
    nb::class_<world::ColliderComponent>(m, "Collider", "A sphere (centre a) or capsule (a - b) in its node's frame.")
        .def_rw("shape", &world::ColliderComponent::shape)
        .def_prop_rw("a", [](world::ColliderComponent& c) { return tuple3(c.a); },
                     [](world::ColliderComponent& c, std::array<float, 3> v) { c.a = {v[0], v[1], v[2]}; })
        .def_prop_rw("b", [](world::ColliderComponent& c) { return tuple3(c.b); },
                     [](world::ColliderComponent& c, std::array<float, 3> v) { c.b = {v[0], v[1], v[2]}; })
        .def_rw("r", &world::ColliderComponent::r)
        .def_rw("layers", &world::ColliderComponent::layers)
        .def_rw("user", &world::ColliderComponent::user)
        .def_rw("priority", &world::ColliderComponent::priority)
        .def_rw("enabled", &world::ColliderComponent::enabled);
    m.def("sphere",
          [](std::array<float, 3> c, float r, uint32_t layers, uint32_t user, int priority) {
              return world::ColliderComponent{world::ColliderComponent::Sphere, {c[0], c[1], c[2]}, {c[0], c[1], c[2]}, r,
                                              layers, user, priority, true};
          },
          "centre"_a, "r"_a, "layers"_a = 1u, "user"_a = 0u, "priority"_a = 0);
    m.def("capsule",
          [](std::array<float, 3> a, std::array<float, 3> b, float r, uint32_t layers, uint32_t user, int priority) {
              return world::ColliderComponent{world::ColliderComponent::Capsule, {a[0], a[1], a[2]}, {b[0], b[1], b[2]}, r,
                                              layers, user, priority, true};
          },
          "a"_a, "b"_a, "r"_a, "layers"_a = 1u, "user"_a = 0u, "priority"_a = 0);

    struct PyHit {
        PyNode node;
        float distance;
        std::tuple<float, float, float> point;
        uint32_t layers, user;
    };
    nb::class_<PyHit>(m, "Hit")
        .def_ro("node", &PyHit::node)
        .def_ro("distance", &PyHit::distance)
        .def_ro("point", &PyHit::point)
        .def_ro("layers", &PyHit::layers)
        .def_ro("user", &PyHit::user)
        .def("__repr__", [](PyHit& h) { return "Hit(distance=" + std::to_string(h.distance) + ", user=" + std::to_string(h.user) + ")"; });
    struct PyWorldCollider {
        PyNode node;
        world::ColliderComponent::Shape shape;
        std::tuple<float, float, float> a, b;
        float r;
        uint32_t layers, user;
        int priority;
    };
    nb::class_<PyWorldCollider>(m, "WorldCollider", "A collider in world space (world.colliders()).")
        .def_ro("node", &PyWorldCollider::node)
        .def_ro("shape", &PyWorldCollider::shape)
        .def_ro("a", &PyWorldCollider::a)
        .def_ro("b", &PyWorldCollider::b)
        .def_ro("r", &PyWorldCollider::r)
        .def_ro("layers", &PyWorldCollider::layers)
        .def_ro("user", &PyWorldCollider::user)
        .def_ro("priority", &PyWorldCollider::priority)
        .def_prop_ro("centre", [](PyWorldCollider& c) {
            auto [ax, ay, az] = c.a;
            auto [bx, by, bz] = c.b;
            return std::tuple<float, float, float>{(ax + bx) / 2, (ay + by) / 2, (az + bz) / 2};
        });

    nb::class_<PyRig>(m, "Rig", "A rigid rig loaded with engine.load_rigs() (docs/api.md §4).")
        .def_prop_ro("name", [](PyRig& r) { return r.data().name; })
        .def_prop_ro("anims", [](PyRig& r) {
            std::vector<std::string> v;
            for (const auto& a : r.data().anims) v.push_back(a.name);
            return v;
        })
        .def_prop_ro("bones", [](PyRig& r) {
            std::vector<std::string> v;
            for (const auto& b : r.data().bones) v.push_back(b.name);
            return v;
        })
        .def_prop_ro("slots", [](PyRig& r) { return r.data().slots.size(); })
        .def_prop_ro("attach", [](PyRig& r) {
            std::vector<std::string> v;
            for (const auto& a : r.data().attach) v.push_back(a.name);
            return v;
        })
        .def("anim_index", [](PyRig& r, nb::handle a) { return r.anim_index(a); }, "anim"_a)
        .def("events", [](PyRig& r, nb::handle a) {
            int i = r.anim_index(a);
            nb::list out;
            for (size_t k = 0; k < r.data().anims[size_t(i)].events.size(); k++) out.append(event_dict(r.data(), i, int(k)));
            return out;
        }, "anim"_a)
        .def("pose",
             [](PyRig& r, nb::handle a, float phase) {
                 std::vector<glm::mat4> rig_space;
                 world::pose_rig_space(r.data(), r.anim_index(a), phase, rig_space);
                 nb::list out;
                 for (const glm::mat4& w : rig_space) {
                     out.append(nb::make_tuple(w[0][0], w[1][0], w[2][0], w[3][0], w[0][1], w[1][1], w[2][1], w[3][1],
                                               w[0][2], w[1][2], w[2][2], w[3][2]));
                 }
                 return out;
             },
             "anim"_a, "phase"_a,
             "Rig-space transform of every bone, row-major 3x4 (12 numbers): the C++ pose, for tests and for "
             "games that still compute colliders themselves.")
        .def("attach_position",
             [](PyRig& r, const std::string& name, nb::handle a, float phase) {
                 const asset::RigData& d = r.data();
                 auto p = std::find_if(d.attach.begin(), d.attach.end(), [&](const auto& x) { return x.name == name; });
                 if (p == d.attach.end()) throw nb::value_error(("alia_engine: no attach point " + name).c_str());
                 std::vector<glm::mat4> rig_space;
                 world::pose_rig_space(d, r.anim_index(a), phase, rig_space);
                 return tuple3(glm::vec3(rig_space[size_t(p->bone)] * glm::vec4(p->offset[0], p->offset[1], p->offset[2], 1)));
             },
             "name"_a, "anim"_a, "phase"_a,
             "Where an attach point is in rig space for a pose, without spawning anything (where the hand will be).");

    nb::class_<PyAnimator>(m, "Animator")
        .def_prop_rw("anim", [](PyAnimator& a) { return a.node.a().anim; },
                     [](PyAnimator& a, nb::handle v) {
                         auto& an = a.node.a();
                         PyRig rig{a.node.engine_obj, an.rig};
                         an.anim = rig.anim_index(v);
                     },
                     "Index (or name, when setting) of the animation playing.")
        .def_prop_rw("phase", [](PyAnimator& a) { return a.node.a().phase; },
                     [](PyAnimator& a, float v) { a.node.a().phase = v; },
                     "0..256 for a loop (wraps), 0..255 otherwise; set it every step to drive the animation "
                     "from the game's own clock.")
        .def_prop_rw("speed", [](PyAnimator& a) { return a.node.a().speed; },
                     [](PyAnimator& a, float v) { a.node.a().speed = v; },
                     "Phase units per second the engine advances by itself; 0: the game sets phase.")
        .def("play",
             [](PyAnimator& a, nb::handle anim, float speed, float phase, float blend, int layer, nb::handle mask,
                std::optional<float> out) {
                 auto& an = a.node.a();
                 PyRig rig{a.node.engine_obj, an.rig};
                 const int index = rig.anim_index(anim);
                 if (layer == 0) {
                     if (!mask.is_none() || out) throw nb::value_error("mask and out are for layers 1..3 (layer 0 is the whole rig)");
                     a.node.w().crossfade(a.node.entity, blend);  // from the pose shown now (before the switch)
                     an.anim = index;
                     an.speed = speed;
                     an.phase = phase;
                     return;
                 }
                 if (layer < 1 || layer > world::kAnimLayers) throw nb::value_error("layer: 0 (the base) or 1..3");
                 if (mask.is_none()) throw nb::value_error("a layer needs a mask: a bone name or a list of them");
                 // each name: that bone and every bone below it (rig bones are parent-first)
                 const asset::RigData& r = rig.data();
                 std::vector<std::string> names;
                 if (nb::isinstance<nb::str>(mask)) names.push_back(nb::cast<std::string>(mask));
                 else for (nb::handle h : mask) names.push_back(nb::cast<std::string>(h));
                 std::vector<uint8_t> in(r.bones.size(), 0);
                 for (const std::string& name : names) {
                     auto it = std::find_if(r.bones.begin(), r.bones.end(), [&](const auto& b) { return b.name == name; });
                     if (it == r.bones.end()) throw nb::value_error(("mask: no bone " + name).c_str());
                     in[size_t(it - r.bones.begin())] = 1;
                 }
                 for (size_t b = 0; b < r.bones.size(); b++)
                     if (r.bones[b].parent >= 0 && in[size_t(r.bones[b].parent)]) in[b] = 1;
                 a.node.w().play_layer(a.node.entity, layer, index, speed, phase, std::move(in), blend, out.value_or(-1.0f));
             },
             "anim"_a, "speed"_a = 64.0f, "phase"_a = 0.0f, "blend"_a = 0.0f, "layer"_a = 0, "mask"_a = nb::none(),
             "out"_a = nb::none(),
             "Start an animation (name or index); speed in phase units/s. blend: seconds to ease from the pose shown "
             "now into it (a crossfade: idle -> wave without a snap); 0 switches at once. layer 1..3: over the base "
             "(layer 0), driving only mask's bones (a bone name or a list: each with the bones below it), fading in "
             "over blend; it replaces their pose, weighted. out (layers, one-shot clips): fade out over that many "
             "seconds once it ends (None: hold the last frame).")
        .def("stop",
             [](PyAnimator& a, int layer, float blend) {
                 if (layer < 1 || layer > world::kAnimLayers) throw nb::value_error("stop: layer 1..3 (layer 0 always plays)");
                 a.node.w().stop_layer(a.node.entity, layer, blend);
             },
             "layer"_a, "blend"_a = 0.0f, "Fade a layer out over blend seconds; then its bones show the layers below.")
        .def("layer_weight",
             [](PyAnimator& a, int layer, float weight) {
                 if (!a.node.w().set_layer_weight(a.node.entity, layer, weight)) throw nb::value_error("layer: 1..3");
             },
             "layer"_a, "weight"_a, "Hold a layer at part strength (0..1; it still replaces, weighted).")
        .def("layer_active",
             [](PyAnimator& a, int layer) {
                 if (layer == 0) return true;
                 const world::AnimLayer* l = a.node.w().layer(a.node.entity, layer);
                 if (!l) throw nb::value_error("layer: 0..3");
                 return l->active;
             },
             "layer"_a, "Is the layer on (playing, or fading out)? Layer 0 always is.")
        .def_prop_ro("blending", [](PyAnimator& a) { return a.node.a().blend_time > 0; },
                     "True while a crossfade (play(..., blend=)) is still easing in.")
        .def_prop_ro("fired",
                     [](PyAnimator& a) {
                         auto& an = a.node.a();
                         const asset::RigData& rig = *a.node.w().rig(an.rig);
                         nb::list out;
                         for (const auto& f : an.fired) {
                             nb::dict d = event_dict(rig, f.anim, f.index);
                             d["layer"] = f.layer;
                             out.append(d);
                         }
                         return out;
                     },
                     "Events crossed in the last logic step: dicts with type, phase, anim and the event's own keys.");

    nb::class_<PyActions>(m, "Actions", "Named input actions bound to buttons and sticks; read them in fixed_update.")
        .def("bind",
             [](PyActions& a, const std::string& name, nb::args buttons) {
                 uint32_t mask = 0;
                 for (nb::handle b : buttons) mask |= button_of(b);
                 a.map().bind(name, mask);
             },
             "name"_a, "buttons"_a, "Any of these buttons (ae.SOUTH or \"SOUTH\"); binding again replaces.")
        .def("bind_axis",
             [](PyActions& a, const std::string& name, const std::string& stick, float dead_zone) {
                 using S = runtime::ActionMap::Stick;
                 a.map().bind_axis(name, choice<S>(stick, {{"left", S::Left}, {"right", S::Right}, {"dpad", S::Dpad}}, "stick"),
                                   dead_zone);
             },
             "name"_a, "stick"_a, "dead_zone"_a = 0.0f, "A stick (\"left\", \"right\") or the d-pad (\"dpad\"); radial dead zone 0..1.")
        .def("unbind", [](PyActions& a, const std::string& name) { a.map().unbind(name); }, "name"_a)
        .def("clear", [](PyActions& a) { a.map().clear(); })
        .def("held", [](PyActions& a, const std::string& name) { return a.map().held(name, a.in()); }, "name"_a)
        .def("pressed", [](PyActions& a, const std::string& name) { return a.map().pressed(name, a.in()); }, "name"_a,
             "Went down since the last step (taps shorter than a step still count).")
        .def("axis",
             [](PyActions& a, const std::string& name) {
                 glm::vec2 v = a.map().axis(name, a.in());
                 return std::make_pair(v.x, v.y);
             },
             "name"_a, "(x, y), -1..1, +x right, +y down (like Input).")
        .def("bindings",
             [](PyActions& a) {
                 nb::dict out;
                 for (auto& [name, mask] : a.map().buttons()) {
                     nb::list l;
                     for (auto& [bn, bit] : kButtonNames)
                         if (mask & bit) l.append(bn);
                     out[name.c_str()] = l;
                 }
                 for (auto& [name, ax] : a.map().axes()) {
                     const char* stick = ax.stick == runtime::ActionMap::Stick::Left ? "left"
                                         : ax.stick == runtime::ActionMap::Stick::Right ? "right" : "dpad";
                     nb::dict d;
                     d["stick"] = stick;
                     d["dead_zone"] = ax.dead_zone;
                     out[name.c_str()] = d;
                 }
                 return out;
             },
             "{name: [button names] or {\"stick\", \"dead_zone\"}}: JSON-friendly, for a save.")
        .def("load",
             [](PyActions& a, nb::dict table) {
                 a.map().clear();
                 using S = runtime::ActionMap::Stick;
                 for (auto [k, v] : table) {
                     std::string name = nb::cast<std::string>(k);
                     if (nb::isinstance<nb::dict>(v)) {
                         nb::dict d = nb::cast<nb::dict>(v);
                         std::string stick = nb::cast<std::string>(d["stick"]);
                         float dz = d.contains("dead_zone") ? nb::cast<float>(d["dead_zone"]) : 0.0f;
                         a.map().bind_axis(name, choice<S>(stick, {{"left", S::Left}, {"right", S::Right}, {"dpad", S::Dpad}}, "stick"), dz);
                     } else {
                         uint32_t mask = 0;
                         for (nb::handle b : nb::cast<nb::list>(v)) mask |= button_of(b);
                         a.map().bind(name, mask);
                     }
                 }
             },
             "table"_a, "Replace every binding with a bindings() table (e.g. read back from a save).");

    nb::class_<PySound>(m, "Sound", "A sound loaded with engine.audio.load (16-bit PCM WAV).")
        .def_prop_ro("seconds", [](PySound& s) {
            const audio::Sound* d = nb::cast<PyEngine&>(s.engine_obj).get().mixer().sound(s.id);
            return d ? double(d->frames()) / d->rate : 0.0;
        })
        .def_prop_ro("rate", [](PySound& s) { return nb::cast<PyEngine&>(s.engine_obj).get().mixer().sound(s.id)->rate; })
        .def_prop_ro("channels", [](PySound& s) { return nb::cast<PyEngine&>(s.engine_obj).get().mixer().sound(s.id)->channels; });

    nb::class_<PyVoice>(m, "Voice", "One playing sound (engine.audio.play); goes stale when it ends.")
        .def_prop_ro("playing", [](PyVoice& v) { return v.m().playing(v.id); })
        .def("stop", [](PyVoice& v, float fade) { v.m().stop(v.id, fade); }, "fade"_a = 0.0f, "Now, or fading out over `fade` s.")
        .def("set_volume", [](PyVoice& v, float volume, float fade) { v.m().set_volume(v.id, volume, fade); }, "volume"_a,
             "fade"_a = 0.0f)
        .def("set_pan", [](PyVoice& v, float pan) { v.m().set_pan(v.id, pan); }, "pan"_a);

    nb::class_<runtime::Lens::Mode>(m, "LensMode",
                                      "The sensor mode the camera runs in. Intrinsics in the raw frame's pixels, before "
                                      "turn; measured False: the module's typical values, not this unit's.")
        .def_ro("width", &runtime::Lens::Mode::width)
        .def_ro("height", &runtime::Lens::Mode::height)
        .def_ro("fps", &runtime::Lens::Mode::fps)
        .def_ro("turn", &runtime::Lens::Mode::turn)
        .def_ro("order", &runtime::Lens::Mode::order)
        .def_ro("fx", &runtime::Lens::Mode::fx)
        .def_ro("fy", &runtime::Lens::Mode::fy)
        .def_ro("cx", &runtime::Lens::Mode::cx)
        .def_ro("cy", &runtime::Lens::Mode::cy)
        .def_ro("k1", &runtime::Lens::Mode::k1)
        .def_ro("k2", &runtime::Lens::Mode::k2)
        .def_ro("p1", &runtime::Lens::Mode::p1)
        .def_ro("p2", &runtime::Lens::Mode::p2)
        .def_ro("k3", &runtime::Lens::Mode::k3)
        .def_ro("measured", &runtime::Lens::Mode::measured)
        .def_ro("line_time_ns", &runtime::Lens::Mode::line_time_ns);
    nb::class_<runtime::Lens::Frame>(m, "LensFrame", "The newest frame the camera sent.")
        .def_ro("sequence", &runtime::Lens::Frame::sequence)
        .def_ro("timestamp_ns", &runtime::Lens::Frame::timestamp_ns, "CLOCK_MONOTONIC, end of exposure")
        .def_ro("exposure_us", &runtime::Lens::Frame::exposure_us)
        .def_ro("gain", &runtime::Lens::Frame::gain)
        .def_ro("wb_red", &runtime::Lens::Frame::wb_red)
        .def_ro("wb_blue", &runtime::Lens::Frame::wb_blue)
        .def_ro("colour_temperature", &runtime::Lens::Frame::colour_temperature);
    nb::class_<PyPhoto>(m, "Photo", "A photo being taken (Lens.photo()): done, then jpeg or error.")
        .def_prop_ro("done", [](PyPhoto& p) { return p.p() && p.p()->done; })
        .def_prop_ro("jpeg",
                     [](PyPhoto& p) -> nb::object {
                         const auto* r = p.p();
                         if (!r || !r->done || r->jpeg.empty()) return nb::none();
                         return nb::bytes(reinterpret_cast<const char*>(r->jpeg.data()), r->jpeg.size());
                     },
                     "The photo (JPEG bytes: upright, the camera's current field of view), or None.")
        .def_prop_ro("error", [](PyPhoto& p) -> nb::object {
            const auto* r = p.p();
            if (!r) return nb::str("the engine closed");
            if (!r->done || r->error.empty()) return nb::none();
            return nb::str(r->error.c_str());
        });
    nb::class_<PyAssets>(m, "Assets", "What e.load_assets(pack) gives: plain dicts by name.")
        .def_ro("meshes", &PyAssets::meshes, "{name: mesh id}")
        .def_ro("materials", &PyAssets::materials, "{name: material id}")
        .def_ro("textures", &PyAssets::textures, "{name: Texture}")
        .def_ro("rigs", &PyAssets::rigs, "{name: Rig}")
        .def("__repr__", [](PyAssets& a) {
            return "<Assets: " + std::to_string(a.meshes.size()) + " meshes, " + std::to_string(a.materials.size()) +
                   " materials, " + std::to_string(a.textures.size()) + " textures, " + std::to_string(a.rigs.size()) + " rigs>";
        });

    nb::class_<PyTexture>(m, "Texture",
                          "A texture (docs/textures.md): an image on the GPU, for hud_image (and, later, materials); Engine.lens.texture is the camera's image.")
        .def_prop_ro("width", [](PyTexture& t) { auto* i = t.info(); return t.id == runtime::Engine::kLensTexture ? t.e().lens().image_width() : i ? i->width : 0; })
        .def_prop_ro("height", [](PyTexture& t) { auto* i = t.info(); return t.id == runtime::Engine::kLensTexture ? t.e().lens().image_height() : i ? i->height : 0; })
        .def_prop_ro("ready",
                     [](PyTexture& t) {
                         if (t.id == runtime::Engine::kLensTexture) return bool(t.e().lens().image());
                         auto* i = t.info();
                         return i && i->ready;
                     },
                     "True once it's on the GPU (load_texture_async: after a few frames).")
        .def_prop_ro("done",
                     [](PyTexture& t) {
                         if (t.id == runtime::Engine::kLensTexture) return true;
                         auto* i = t.info();
                         return !i || i->ready || !i->error.empty();
                     },
                     "Loaded or failed (then error).")
        .def_prop_ro("regions",
                     [](PyTexture& t) {
                         nb::dict out;
                         if (auto* i = t.info())
                             for (auto& [name, r] : i->regions) out[name.c_str()] = nb::make_tuple(r[0], r[1], r[2], r[3]);
                         return out;
                     },
                     "An atlas's named parts (from a pack: alia_import.add_atlas), {name: (u0, v0, u1, v1)} (0..1, "
                     "top-left origin): a material's uv_rect, hud_image's src. {} for other textures.")
        .def_prop_ro("format",
                     [](PyTexture& t) {
                         auto* i = t.info();
                         return !i || i->format == 0 ? "rgba8" : i->format == 2 ? "etc2a" : "etc2";
                     },
                     "'rgba8' (decoded images, made in code), 'etc2' or 'etc2a' (compressed in a pack, docs/textures.md T3c).")
        .def_prop_ro("gpu_bytes", [](PyTexture& t) { auto* i = t.info(); return i ? i->gpu_bytes() : size_t(0); },
                     "Its size on the GPU, mip levels included.")
        .def_prop_ro("error", [](PyTexture& t) -> nb::object {
            auto* i = t.info();
            if (t.id == runtime::Engine::kLensTexture || (i && i->error.empty())) return nb::none();
            return nb::str(i ? i->error.c_str() : "destroyed");
        })
        .def("update",
             [](PyTexture& t, const nb::bytes& rgba, std::optional<std::array<int, 4>> rect) {
                 std::string err;
                 if (t.id == runtime::Engine::kLensTexture) throw nb::value_error("the camera's texture is the camera's");
                 const auto* px = reinterpret_cast<const uint8_t*>(rgba.data());
                 bool ok = rect ? t.e().update_texture_rect(t.id, (*rect)[0], (*rect)[1], (*rect)[2], (*rect)[3], px, rgba.size(), &err)
                                : t.e().update_texture(t.id, px, rgba.size(), &err);
                 if (!ok) throw nb::value_error(err.c_str());
             },
             "rgba"_a, "rect"_a = nb::none(),
             "New pixels, top row first: the whole texture (width * height * 4 bytes), or only rect=(x, y, w, h) "
             "(from the top-left; w * h * 4 bytes): painting tools, part edits.")
        .def("destroy", [](PyTexture& t) { if (t.id != runtime::Engine::kLensTexture) t.e().destroy_texture(t.id); },
             "Free it (GPU memory); drawing it afterwards draws nothing.");

    nb::class_<PyMotion>(m, "Motion",
                         "The gamepad's motion sensors, Engine.motion (docs/api.md §7): off until enabled. Axes are the "
                         "gamepad's: +x right, +y out of the screen's face, +z towards the player. Read in fixed_update.")
        .def_prop_ro("available", [](PyMotion& p) { return p.m().available(); },
                     "Sensors found (or samples fed). False on a PC, a simulator without them, headless runs: then "
                     "every reading is 0.")
        .def_prop_rw("enabled", [](PyMotion& p) { return p.m().enabled(); },
                     [](PyMotion& p, bool on) { p.m().set_enabled(on); },
                     "Read the sensors (default False: the device is opened only while True).")
        .def_prop_ro("accel", [](PyMotion& p) { return vec3(p.m().accel()); },
                     "(x, y, z) m/s², this step's mean: gravity's reaction plus movement; lying flat, screen up, about "
                     "(0, 9.8, 0).")
        .def_prop_ro("gyro", [](PyMotion& p) { return vec3(p.m().gyro()); },
                     "(x, y, z) rad/s, this step's mean, right-handed about each axis.")
        .def_prop_ro("turn", [](PyMotion& p) { return vec3(p.m().turn()); },
                     "(x, y, z) radians turned during this step, integrated sample by sample (gyro aiming: "
                     "independent of the frame rate; 0 across a pause).")
        .def(
            "samples",
            [](PyMotion& p) {
                nb::list out;
                for (const platform::MotionSample& s : p.m().samples())
                    out.append(nb::make_tuple(s.t, s.dt, vec3(s.accel), vec3(s.gyro)));
                return out;
            },
            "This step's samples, oldest first: (t, dt, accel, gyro); t in s on the sensor's clock, dt s since the "
            "previous one (0 after a gap).")
        .def(
            "feed",
            [](PyMotion& p, std::array<float, 3> accel, std::array<float, 3> gyro, double dt) {
                p.m().feed(accel, gyro, dt);
            },
            "accel"_a, "gyro"_a, "dt"_a = 0.01,
            "A sample as if from the sensors, dt s after the previous one (tests, headless runs); makes available "
            "True. Ignored while not enabled.");

    nb::class_<PyLens>(m, "Lens",
                            "The handheld's camera, Engine.lens (docs/camera.md; not World.camera, the view into the scene). The cart's manifest declares [permissions] camera; "
                            "the first open() asks the user (state 'pending'; the system pauses the game while it asks).")
        .def(
            "open",
            [](PyLens& c, std::optional<int> w, std::optional<int> h, bool full_fov) {
                runtime::Engine& e = c.e();
                c.c().open(w.value_or(e.scene_width()), h.value_or(e.scene_height()), full_fov);
            },
            "width"_a = nb::none(), "height"_a = nb::none(), "full_fov"_a = true,
            "Ask for the camera, at the size you draw it (default: the scene's); full_fov False allows a centre crop "
            "(narrower, cheaper). Never blocks: watch state. Open already: nothing (close() first for another size).")
        .def("close", [](PyLens& c) { c.e().close_lens(); }, "Done with it: the sensor powers down.")
        .def_prop_ro("state", [](PyLens& c) { return runtime::Lens::name(c.c().state()); },
                     "closed, starting, pending (asking the user), running, paused; or why not: denied, revoked, busy, "
                     "unavailable, suspended, failed.")
        .def_prop_ro("message", [](PyLens& c) { return c.c().message(); }, "What went wrong (for developers).")
        .def_prop_ro("size",
                     [](PyLens& c) -> std::optional<std::pair<int, int>> {
                         if (!c.c().image()) return std::nullopt;
                         return std::pair{c.c().image_width(), c.c().image_height()};
                     },
                     "The image's size (turned upright), or None until the first frame.")
        .def_prop_ro("mode", [](PyLens& c) { return c.c().mode(); })
        .def_prop_ro("frame", [](PyLens& c) { return c.c().frame(); })
        .def_prop_ro("texture", [](PyLens& c) { return PyTexture{c.engine_obj, runtime::Engine::kLensTexture}; },
                     "The camera's image as a texture (hud_image; later materials), new each frame.")
        .def_prop_ro("zero_copy", [](PyLens& c) { return c.c().zero_copy(); },
                     "True when the GPU reads the frames in place (the handheld); False: copied (some simulators).")
        .def("photo",
             [](PyLens& c, bool scene, bool hud, std::pair<int, int> size) {
                 return PyPhoto{c.engine_obj, c.e().take_photo(scene, hud, size.first, size.second)};
             },
             "scene"_a = false, "hud"_a = false, "size"_a = std::pair{1920, 1080},
             "Take a photo, asynchronously: a Photo; poll .done. Only while the camera is open (else .error). "
             "Alone (the default): the camera's full-resolution JPEG. scene / hud: composited like a game's photo "
             "mode: the frame on screen, rendered again at size with the photo in place of the live image, the 3D "
             "world and / or the HUD in it (HUD scaled up, blocky). The engine doesn't keep it: save .jpeg yourself.");

    nb::class_<PyAudio>(m, "Audio",
                        "The engine's mixer (docs/api.md §7): one 48 kHz stereo stream to the system; music and effects "
                        "buses. Headless there is no device: mix() renders by hand.")
        .def("load",
             [](PyAudio& a, nb::handle source) {
                 std::string err;
                 uint32_t id;
                 if (nb::isinstance<nb::bytes>(source)) {
                     auto b = nb::cast<nb::bytes>(source);
                     const auto* p = reinterpret_cast<const uint8_t*>(b.data());
                     id = a.e().load_sound(std::vector<uint8_t>(p, p + b.size()), &err);
                 } else {
                     id = a.e().load_sound(nb::cast<std::string>(source), &err);
                 }
                 if (!id) throw std::runtime_error("alia_engine: " + err);
                 return PySound{a.engine_obj, id};
             },
             "source"_a, "A 16-bit PCM WAV (a path, relative to the cart's content/, or its bytes), mono or stereo, any rate.")
        .def("play",
             [](PyAudio& a, PySound& s, float volume, float pan, float pitch, bool loop, double loop_start, double end,
                float fade_in, const std::string& bus) {
                 return PyVoice{a.engine_obj, a.e().mixer().play(s.id, play_params(volume, pan, pitch, loop, loop_start, end, fade_in, bus))};
             },
             "sound"_a, "volume"_a = 1.0f, "pan"_a = 0.0f, "pitch"_a = 1.0f, "loop"_a = false, "loop_start"_a = 0.0,
             "end"_a = 0.0, "fade_in"_a = 0.0f, "bus"_a = "effects",
             "Play it now -> Voice. pan -1..1; pitch: playback rate; loop_start / end in seconds (end 0: the whole sound). "
             "With all voices busy the quietest effect makes room.")
        .def("play_music",
             [](PyAudio& a, std::optional<PySound*> s, float volume, bool loop, double loop_start, double end, float fade) {
                 if (!s || !*s) {
                     a.e().mixer().stop_music(fade);
                     return;
                 }
                 a.e().mixer().play_music((*s)->id, play_params(volume, 0, 1, loop, loop_start, end, 0, "music"), fade);
             },
             nb::arg("sound").none(), "volume"_a = 1.0f, "loop"_a = true, "loop_start"_a = 0.0, "end"_a = 0.0, "fade"_a = 0.4f,
             "The music track; call it every step if you like: the same sound only changes its volume (over `fade`), "
             "another crossfades, a finished one-shot stays quiet while it is still asked for. None: silence.")
        .def("stop_music", [](PyAudio& a, float fade) { a.e().mixer().stop_music(fade); }, "fade"_a = 0.4f)
        .def_prop_rw("music_volume", [](PyAudio& a) { return a.e().mixer().bus_volume(audio::Bus::Music); },
                     [](PyAudio& a, float v) { a.e().mixer().set_bus_volume(audio::Bus::Music, v); }, "The music bus, 0..1.")
        .def_prop_rw("sfx_volume", [](PyAudio& a) { return a.e().mixer().bus_volume(audio::Bus::Effects); },
                     [](PyAudio& a, float v) { a.e().mixer().set_bus_volume(audio::Bus::Effects, v); }, "The effects bus, 0..1.")
        .def_prop_ro("voices", [](PyAudio& a) { return a.e().mixer().stats().voices; })
        .def_prop_ro("device",
                     [](PyAudio& a) -> nb::object {
                         if (!a.e().audio_device().is_open()) return nb::none();
                         audio::DeviceStats s = a.e().audio_device().stats();
                         nb::dict d;
                         d["rate"] = s.rate;
                         d["sample_frames"] = s.sample_frames;
                         d["callbacks"] = s.callbacks;
                         d["late"] = s.late;
                         d["mix_ms_max"] = s.mix_ms_max;
                         return d;
                     },
                     "None without a device; else what it gave us and how it went (late: likely dropouts).")
        .def("mix",
             [](PyAudio& a, int frames) {
                 if (a.e().audio_device().is_open()) throw std::runtime_error("alia_engine: the device is mixing (mix() is for headless)");
                 std::vector<float> out(size_t(std::max(frames, 0)) * 2);
                 a.e().mixer().mix(out.data(), int(out.size() / 2));
                 return nb::bytes(reinterpret_cast<const char*>(out.data()), out.size() * sizeof(float));
             },
             "frames"_a, "Headless: render the next `frames` (48 kHz) as interleaved stereo float32 bytes.");

    nb::class_<PyParticles>(m, "Particles", "A particle template (Engine.particles); spawn emitters from it.")
        .def_prop_ro("id", [](PyParticles& p) { return p.id; });

    nb::class_<PyEmitter, PyNode>(m, "Emitter", "A node that spawns particles from a template.")
        .def("burst",
             [](PyEmitter& n, int count, std::optional<std::array<float, 3>> at, std::optional<int> tint) {
                 n.em();
                 glm::vec3 p = at ? glm::vec3((*at)[0], (*at)[1], (*at)[2]) : glm::vec3(0.0f);
                 n.w().burst(n.entity, count, at ? &p : nullptr, tint ? colour_of(tint, "tint") : -1);
             },
             "count"_a, "at"_a = nb::none(), "tint"_a = nb::none(),
             "count particles now: from the emitter, or from `at` (world space; directions still in the "
             "emitter's frame), tinted `tint` instead of the template's.")
        .def_prop_rw("rate", [](PyEmitter& n) { return n.em().rate; }, [](PyEmitter& n, float v) { n.em().rate = std::max(v, 0.0f); },
                     "Particles per second (0: bursts only).")
        .def_prop_rw("time_scale", [](PyEmitter& n) { return n.em().time_scale; },
                     [](PyEmitter& n, float v) { n.em().time_scale = std::max(v, 0.0f); }, "Slow motion; 0 holds them (hit stop).")
        .def_prop_ro("count", [](PyEmitter& n) { return n.em().particles.size(); }, "Particles alive.")
        .def("clear", [](PyEmitter& n) { n.em().particles.clear(); });

    nb::class_<PyIk>(m, "Ik", "An IK constraint on a rig (RigNode.look_at / two_bone, docs/api.md §4.1).")
        .def_prop_rw("target",
                     [](PyIk& k) -> nb::object {
                         auto& c = k.c();
                         if (c.target != entt::null) return nb::cast(PyNode{k.node.engine_obj, c.target});
                         return nb::cast(tuple3(c.point));
                     },
                     [](PyIk& k, nb::handle t) { set_target(k.c(), t); }, "A node (followed every step) or a point.")
        .def_prop_rw("weight", [](PyIk& k) { return k.c().weight; }, [](PyIk& k, float v) { k.c().weight = std::clamp(v, 0.0f, 1.0f); },
                     "0: the animation as it is, 1: the constraint fully.")
        .def_prop_rw("enabled", [](PyIk& k) { return k.c().enabled; }, [](PyIk& k, bool v) { k.c().enabled = v; })
        .def_prop_rw("max_angle", [](PyIk& k) { return k.c().max_angle; }, [](PyIk& k, float v) { k.c().max_angle = v; },
                     "look_at: radians it may turn away from the animated direction.")
        .def_prop_rw("pole", [](PyIk& k) { return tuple3(k.c().pole); },
                     [](PyIk& k, std::array<float, 3> v) { k.c().pole = {v[0], v[1], v[2]}; },
                     "two_bone: the side the joint bends towards (rig frame).")
        .def("remove", [](PyIk& k) {
            auto& ik = k.node.a().ik;
            ik.erase(std::remove_if(ik.begin(), ik.end(), [&](const auto& c) { return c.id == k.id; }), ik.end());
        });

    nb::class_<PyRigNode, PyNode>(m, "RigNode", "A rig in the world: the root node; bones, slots and attach points are its descendants.")
        .def_prop_ro("animator", [](PyRigNode& n) {
            n.a();
            return PyAnimator{n};
        })
        .def("bone",
             [](PyRigNode& n, nb::handle which) {
                 auto& an = n.a();
                 const asset::RigData& rig = *n.w().rig(an.rig);
                 if (nb::isinstance<nb::str>(which)) {
                     std::string name = nb::cast<std::string>(which);
                     for (size_t i = 0; i < rig.bones.size(); i++)
                         if (rig.bones[i].name == name) return PyNode{n.engine_obj, an.bones[i]};
                     throw nb::value_error(("alia_engine: no bone " + name).c_str());
                 }
                 size_t i = nb::cast<size_t>(which);
                 if (i >= an.bones.size()) throw nb::value_error("alia_engine: no such bone");
                 return PyNode{n.engine_obj, an.bones[i]};
             },
             "bone"_a, "A bone's node (name or index): its mesh, tint, visible ... are yours to change.")
        .def("slot",
             [](PyRigNode& n, size_t i) {
                 auto& an = n.a();
                 if (i >= an.slots.size()) throw nb::value_error("alia_engine: no such slot");
                 return PyNode{n.engine_obj, an.slots[i]};
             },
             "index"_a, "A part slot's node; set its mesh to fit a variant (mesh 0: empty).")
        .def("slot_variant",
             [](PyRigNode& n, size_t i, size_t variant) {
                 auto& an = n.a();
                 const asset::RigData& rig = *n.w().rig(an.rig);
                 if (i >= an.slots.size() || variant >= rig.slots[i].variants.size())
                     throw nb::value_error("alia_engine: no such slot or variant");
                 const std::string& mesh = rig.slots[i].variants[variant];
                 n.w().renderer(an.slots[i]).mesh = mesh.empty() ? 0 : nb::cast<PyEngine&>(n.engine_obj).get().mesh_named(mesh);
                 if (auto* c = n.w().registry().try_get<world::ColliderComponent>(an.slots[i])) c->enabled = variant != 0;
             },
             "index"_a, "variant"_a,
             "Fit the rig's own variant (0: empty) by its mesh name; the slot's collider is on with a variant, off without.")
        .def("look_at",
             [](PyRigNode& n, nb::handle bone, nb::handle target, std::array<float, 3> axis, float max_angle, float weight) {
                 auto& an = n.a();
                 world::IkConstraint c;
                 c.kind = world::IkConstraint::LookAt;
                 c.id = an.next_ik++;
                 c.bone = bone_index(*n.w().rig(an.rig), bone);
                 c.axis = {axis[0], axis[1], axis[2]};
                 c.max_angle = max_angle;
                 c.weight = std::clamp(weight, 0.0f, 1.0f);
                 set_target(c, target);
                 an.ik.push_back(c);
                 return PyIk{n, c.id};
             },
             "bone"_a, "target"_a, "axis"_a = std::array<float, 3>{0, 0, 1}, "max_angle"_a = 3.14159265f, "weight"_a = 1.0f,
             "Turn a bone so its axis (bone frame) points at the target (a node or a point), at most max_angle radians "
             "from where the animation has it.")
        .def("two_bone",
             [](PyRigNode& n, nb::handle upper, nb::handle lower, nb::handle end, nb::handle target,
                std::array<float, 3> pole, float weight) {
                 auto& an = n.a();
                 const asset::RigData& rig = *n.w().rig(an.rig);
                 world::IkConstraint c;
                 c.kind = world::IkConstraint::TwoBone;
                 c.id = an.next_ik++;
                 c.bone = bone_index(rig, upper);
                 c.lower = bone_index(rig, lower);
                 if (rig.bones[size_t(c.lower)].parent != c.bone) throw nb::value_error("alia_engine: two_bone: lower must be upper's child");
                 if (nb::isinstance<nb::str>(end)) {  // an attach point on the lower bone, or a bone hanging from it
                     std::string name = nb::cast<std::string>(end);
                     bool found = false;
                     for (const auto& p : rig.attach)
                         if (p.name == name && p.bone == c.lower) c.end = {p.offset[0], p.offset[1], p.offset[2]}, found = true;
                     for (const auto& b : rig.bones)
                         if (!found && b.name == name && b.parent == c.lower) c.end = {b.offset[0], b.offset[1], b.offset[2]}, found = true;
                     if (!found) throw nb::value_error(("alia_engine: two_bone: " + name + " is not on the lower bone").c_str());
                 } else {
                     auto p = nb::cast<std::array<float, 3>>(end);
                     c.end = {p[0], p[1], p[2]};
                 }
                 c.pole = {pole[0], pole[1], pole[2]};
                 c.weight = std::clamp(weight, 0.0f, 1.0f);
                 set_target(c, target);
                 an.ik.push_back(c);
                 return PyIk{n, c.id};
             },
             "upper"_a, "lower"_a, "end"_a, "target"_a, "pole"_a = std::array<float, 3>{0, 0, 1}, "weight"_a = 1.0f,
             "Bend upper and lower (its child) so `end` (an attach point on lower, a bone hanging from it, or a point "
             "in lower's frame) reaches the target; pole (rig frame) is the side the joint bends towards.")
        .def("colliders",
             [](PyRigNode& n, nb::handle which) {
                 auto& an = n.a();
                 const asset::RigData& rig = *n.w().rig(an.rig);
                 size_t i = 0;
                 if (nb::isinstance<nb::str>(which)) {
                     std::string name = nb::cast<std::string>(which);
                     while (i < rig.bones.size() && rig.bones[i].name != name) i++;
                 } else {
                     i = nb::cast<size_t>(which);
                 }
                 if (i >= an.bones.size()) throw nb::value_error("alia_engine: no such bone");
                 std::vector<PyNode> out;
                 for (world::Entity c : n.w().registry().get<world::HierarchyComponent>(an.bones[i]).children)
                     if (n.w().registry().all_of<world::ColliderComponent>(c) &&
                         std::find(an.slots.begin(), an.slots.end(), c) == an.slots.end())  // slots' are the slots'
                         out.push_back(PyNode{n.engine_obj, c});
                 return out;
             },
             "bone"_a, "The nodes carrying the rig's colliders on this bone (name or index).")
        .def("attach_point",
             [](PyRigNode& n, const std::string& name) {
                 world::Entity e = n.w().attach_point(n.entity, name);
                 if (e == entt::null) throw nb::value_error(("alia_engine: no attach point " + name).c_str());
                 return PyNode{n.engine_obj, e};
             },
             "name"_a, "A node on the attach point (created the first time): read its world_position, or parent things to it.");

    nb::class_<PyWorld>(m, "World")
        .def(
            "spawn",
            [](PyWorld& pw, uint32_t mesh, const std::string& name, std::optional<PyNode*> parent,
               std::array<float, 3> position, float yaw, float pitch, float roll, nb::object scale, std::optional<int> tint,
               float fade, render::Light light, bool ground_fog, bool visible, bool active, const std::string& billboard,
               nb::handle uv_rect) {
                world::World& w = pw.w();
                const render::Billboard bb = billboard_of(billboard);
                const std::array<float, 4> uv = uv_rect_of(uv_rect);
                world::Entity e = w.spawn();
                w.set_active(e, active);
                auto& t = w.transform(e);
                t.position = {position[0], position[1], position[2]};
                t.rotation = world::from_ypr(yaw, pitch, roll);
                t.scale = vec3_of(scale, "scale");
                if (parent && *parent && !w.set_parent(e, (*parent)->entity)) {
                    w.destroy(e);
                    throw nb::value_error("alia_engine: bad parent");
                }
                if (mesh) w.renderer(e) = {mesh, colour_of(tint, "tint"), fade, light, ground_fog, visible, bb, uv};
                if (!name.empty()) w.tag(e).name = name;
                w.teleport(e);
                return PyNode{pw.engine_obj, e};
            },
            "mesh"_a = 0, "name"_a = "", "parent"_a = nb::none(), "position"_a = std::array<float, 3>{0, 0, 0},
            "yaw"_a = 0.0f, "pitch"_a = 0.0f, "roll"_a = 0.0f, "scale"_a = nb::cast(1.0f), "tint"_a = nb::none(),
            "fade"_a = 0.0f, "light"_a = render::Light::Material, "ground_fog"_a = true, "visible"_a = true,
            "active"_a = true, "billboard"_a = "none", "uv_rect"_a = nb::none(),
            "A new node (mesh 0: an empty node, e.g. a parent). Stays until destroy(). billboard, uv_rect: as the "
            "Node's (sprites).")
        .def(
            "spawn_rig",
            [](PyWorld& pw, PyRig& rig, std::optional<PyNode*> parent, std::array<float, 3> position, float yaw,
               std::optional<std::map<std::string, uint32_t>> meshes) {
                world::World& w = pw.w();
                PyEngine& eng = nb::cast<PyEngine&>(pw.engine_obj);
                world::Entity root = w.spawn_rig(rig.id, [&](const std::string& name) -> uint32_t {
                    if (meshes) {
                        auto it = meshes->find(name);
                        return it == meshes->end() ? 0 : it->second;
                    }
                    return eng.get().mesh_named(name);
                });
                auto& t = w.transform(root);
                t.position = {position[0], position[1], position[2]};
                t.rotation = world::from_ypr(yaw, 0, 0);
                if (parent && *parent && !w.set_parent(root, (*parent)->entity)) throw nb::value_error("alia_engine: bad parent");
                w.teleport(root);
                return PyRigNode{{pw.engine_obj, root}};
            },
            "rig"_a, "parent"_a = nb::none(), "position"_a = std::array<float, 3>{0, 0, 0}, "yaw"_a = 0.0f,
            "meshes"_a = nb::none(),
            "A rig in the world. Bone meshes are found by name among the meshes loaded from packs (or in `meshes`).")
        .def_prop_ro("camera", [](PyWorld& pw) { return PyCamera{{pw.engine_obj, pw.w().camera()}}; })
        .def(
            "spawn_emitter",
            [](PyWorld& pw, PyParticles& def, std::optional<PyNode*> parent, std::array<float, 3> position, float yaw,
               float pitch, float rate, uint64_t seed) {
                world::World& w = pw.w();
                world::Entity e = w.spawn_emitter(def.id, seed);
                if (e == entt::null) throw nb::value_error("alia_engine: no such particle template");
                auto& t = w.transform(e);
                t.position = {position[0], position[1], position[2]};
                t.rotation = world::from_ypr(yaw, pitch, 0);
                if (parent && *parent && !w.set_parent(e, (*parent)->entity)) throw nb::value_error("alia_engine: bad parent");
                w.teleport(e);
                w.emitter(e)->rate = std::max(rate, 0.0f);
                return PyEmitter{{pw.engine_obj, e}};
            },
            "particles"_a, "parent"_a = nb::none(), "position"_a = std::array<float, 3>{0, 0, 0}, "yaw"_a = 0.0f,
            "pitch"_a = 0.0f, "rate"_a = 0.0f, "seed"_a = 0u,
            "An emitter node (follow something by giving it a parent: an attach point, a bone). Stays until destroy().")
        .def(
            "ray_cast",
            [](PyWorld& pw, std::array<float, 3> o, std::array<float, 3> d, float max_distance, uint32_t layers,
               const std::vector<PyNode*>& exclude) -> nb::object {
                std::vector<world::Entity> ex;
                for (PyNode* n : exclude) ex.push_back(n->entity);
                auto hit = pw.w().ray_cast({o[0], o[1], o[2]}, {d[0], d[1], d[2]}, max_distance, layers, ex);
                if (!hit) return nb::none();
                return nb::cast(PyHit{{pw.engine_obj, hit->node}, hit->distance, tuple3(hit->point), hit->layers, hit->user});
            },
            "origin"_a, "direction"_a, "max_distance"_a = 1e30f, "layers"_a = 0xFFFFFFFFu, "exclude"_a = std::vector<PyNode*>{},
            "Nearest enabled collider sharing a bit with `layers` -> Hit (node, distance, point, layers, user) or None. "
            "exclude: nodes whose colliders, and their descendants', don't count. Ties within 1 mm go to the higher priority.")
        .def(
            "overlap_sphere",
            [](PyWorld& pw, std::array<float, 3> c, float r, uint32_t layers) {
                std::vector<PyHit> out;
                for (auto& h : pw.w().overlap_sphere({c[0], c[1], c[2]}, r, layers))
                    out.push_back({{pw.engine_obj, h.node}, h.distance, tuple3(h.point), h.layers, h.user});
                return out;
            },
            "centre"_a, "r"_a, "layers"_a = 0xFFFFFFFFu,
            "Colliders touching the sphere -> [Hit] (distance: from the centre to their surface, 0 inside).")
        .def(
            "colliders",
            [](PyWorld& pw, uint32_t layers) {
                std::vector<PyWorldCollider> out;
                for (auto& c : pw.w().colliders(layers))
                    out.push_back({{pw.engine_obj, c.node}, c.shape, tuple3(c.a), tuple3(c.b), c.r, c.layers, c.user, c.priority});
                return out;
            },
            "layers"_a = 0xFFFFFFFFu, "Every enabled collider in world space (as it is now, not interpolated).")
        .def(
            "set_ground",
            [](PyWorld& pw, std::vector<float> heights, int n, float cell, std::array<float, 2> origin) {
                if (heights.size() != size_t(n) * size_t(n) || n < 2) throw nb::value_error("set_ground: n x n heights, n >= 2");
                pw.w().set_ground(std::move(heights), n, cell, origin[0], origin[1]);
            },
            "heights"_a, "n"_a, "cell"_a, "origin"_a,
            "The ground heightmap: n x n heights in metres (rows along z), cell metres apart from origin (x, z).")
        .def("ground_height", [](PyWorld& pw, float x, float z) { return pw.w().ground_height(x, z); }, "x"_a, "z"_a,
             "Bilinear, clamped at the edges; 0 without a ground.")
        .def(
            "ray_ground",
            [](PyWorld& pw, std::array<float, 3> o, std::array<float, 3> d, float max_distance) -> nb::object {
                auto t = pw.w().ray_ground({o[0], o[1], o[2]}, {d[0], d[1], d[2]}, max_distance);
                return t ? nb::cast(*t) : nb::none();
            },
            "origin"_a, "direction"_a, "max_distance"_a = 1e30f, "Distance to where the ray meets the ground, or None.")
        .def_prop_ro("environment",
                     [](PyWorld& pw) -> render::FrameDesc& { return nb::cast<PyEngine&>(pw.engine_obj).get().frame(); },
                     nb::rv_policy::reference_internal,
                     "Sky, fog, lights and overlay: the engine's frame (its camera fields follow world.camera).")
        .def_prop_ro("count", [](PyWorld& pw) { return pw.w().count(); })
        .def("clear", [](PyWorld& pw) { pw.w().clear(); })
        .def("begin_step", [](PyWorld& pw) { pw.w().begin_step(); },
             "What ae.run does before each fixed_update (remember transforms for interpolation): for tools and "
             "tests that drive the world without ae.run.")
        .def("end_step",
             [](PyWorld& pw, float dt) {
                 pw.w().update_animators(dt);
                 pw.w().update_particles(dt);
             },
             "dt"_a, "What ae.run does after each fixed_update: advance and pose the animators, simulate the particles.")
        .def(
            "set_transforms",
            [](PyWorld& pw, const std::vector<PyNode*>& nodes, const nb::bytes& data) {
                auto f = view<float>(data, "data");
                if (f.size() != nodes.size() * 10) throw nb::value_error("set_transforms: 10 floats per node");
                world::World& w = pw.w();
                for (size_t i = 0; i < nodes.size(); i++) {
                    if (!w.valid(nodes[i]->entity)) throw std::runtime_error("alia_engine: a node was destroyed");
                    const float* v = &f[i * 10];
                    auto& t = w.transform(nodes[i]->entity);
                    t.position = {v[0], v[1], v[2]};
                    t.rotation = glm::normalize(glm::quat(v[6], v[3], v[4], v[5]));
                    t.scale = {v[7], v[8], v[9]};
                }
            },
            "nodes"_a, "data"_a,
            "Many nodes at once: per node position (3), rotation quaternion x y z w (4), scale (3), float32.");

    m.def("language", &runtime::language,
          "The system's language as a BCP 47 tag (\"zh-CN\", \"en\"): ALIA_LANG in a cart (the Shell's setting, read at "
          "launch), the POSIX locale elsewhere, \"en\" when nothing says otherwise.");
    m.def("choose_language",
          [](const std::vector<std::string>& available, std::optional<std::string> wanted) {
              return runtime::choose_language(available, wanted ? *wanted : runtime::language());
          },
          "available"_a, "wanted"_a = nb::none(),
          "Of the languages the game has, the one to use (as the Shell picks a cart's title): the exact tag, then the "
          "language alone (zh-CN -> zh, zh-Hans), then English, then the first. \"\" when there are none.");
    m.def("localized",
          [](nb::dict table, std::optional<std::string> wanted) -> nb::object {
              std::vector<std::string> tags;
              for (auto [k, v] : table) tags.push_back(nb::cast<std::string>(k));
              std::string tag = runtime::choose_language(tags, wanted ? *wanted : runtime::language());
              return tag.empty() ? nb::none() : nb::borrow(table[tag.c_str()]);
          },
          "table"_a, "wanted"_a = nb::none(), "{language tag: text} -> the text for the language (choose_language).");

    nb::module_ save = m.def_submodule("save", "Cart saves (docs/api.md §7): the Alia Pad cart SDK's save.h. In a cart they go to the "
                                                "sandbox's /save (atomic writes, two previous versions, the cart's quota); "
                                                "elsewhere to ~/.local/share/alia-engine/saves/<app id>.");
    save.def("write",
             [](const std::string& name, nb::bytes data) {
                 if (int r = runtime::saves::write(name, data.data(), data.size()); r < 0)
                     raise_errno(r, name + " in " + (runtime::saves::dir().empty() ? "(no save directory)" : runtime::saves::dir()));
             },
             "name"_a, "data"_a, "Atomically; the two previous versions stay (versions()). Names: [A-Za-z0-9][A-Za-z0-9._-]{0,63}.")
    .def("read",
         [](const std::string& name, int version) -> nb::object {
             auto d = runtime::saves::read(name, version);
             if (!d) return nb::none();
             return nb::bytes(reinterpret_cast<const char*>(d->data()), d->size());
         },
         "name"_a, "version"_a = 0, "The newest readable version (or version 1, 2: older ones); None when there is none.")
    .def("names", &runtime::saves::names)
    .def("versions", &runtime::saves::versions, "name"_a, "Which versions exist: 0 (current), 1, 2.")
    .def("rollback",
         [](const std::string& name, int version) {
             if (int r = runtime::saves::rollback(name, version); r < 0) raise_errno(r, name);
         },
         "name"_a, "version"_a, "Make an older version current (the current one becomes version 1).")
    .def("delete",
         [](const std::string& name) {
             if (int r = runtime::saves::remove(name); r < 0) raise_errno(r, name);
         },
         "name"_a)
    .def("dir", &runtime::saves::dir, "Where saves go now (empty until an Engine opens or set_dir()).")
    .def("set_dir", &runtime::saves::set_dir, "dir"_a, "Use this directory (tools, tests); an Engine won't change it.");

    nb::class_<PyEngine>(m, "Engine")
        .def(nb::init<const std::string&, const std::string&, std::pair<int, int>, std::pair<int, int>, int, bool,
                      bool>(),
             "title"_a = "alia-engine", "app_id"_a = "pad.alia.engine", "size"_a = std::pair{1280, 720},
             "internal"_a = std::pair{640, 360}, "rotate"_a = 0, "headless"_a = false, "vsync"_a = true)
        .def("poll", [](PyEngine& e) { return e.get().poll(); },
             "Pump events and read input; False once the user asked to quit.")
        .def_prop_ro("input", [](PyEngine& e) { return e.get().input(); })
        .def("create_material", &PyEngine::create_material, "material"_a, "-> material id (0 is the default material)")
        .def("update_material",
             [](PyEngine& e, uint32_t id, const render::Material& m) {
                 std::string err;
                 if (!e.get().update_material(id, m, &err)) throw nb::value_error(err.c_str());
             },
             "id"_a, "material"_a, "Changes light, emissive, alpha, fog ... for meshes already built; shading, "
             "color and palette_index only for meshes built afterwards.")
        .def("material",
             [](PyEngine& e, uint32_t id) {
                 const render::Material* m = e.get().material(id);
                 if (!m) throw nb::value_error("no such material");
                 return *m;
             },
             "id"_a, "A copy of material `id` as it is now: change a field, then update_material(id, m).")
        .def("destroy_material",
             [](PyEngine& e, uint32_t id) {
                 std::string err;
                 if (!e.get().destroy_material(id, &err)) throw nb::value_error(err.c_str());
             },
             "id"_a, "Free a material no mesh uses any more (destroy_mesh those first: else ValueError). Its id may be "
             "given to a material created later.")
        .def("create_mesh", &PyEngine::create_mesh, "mesh"_a)
        .def("rumble", [](PyEngine& e, float low, float high, int ms) { return e.get().rumble(low, high, ms); },
             "low"_a, "high"_a, "ms"_a,
             "Rumble the gamepad: low (the left motor, strong) and high (the right, weak) 0..1 for ms from now, "
             "replacing what was playing; rumble(0, 0, 0) stops. Any length (the engine renews it). Returns "
             "can_rumble: False headless, without a gamepad or motors (safe to call anyway).")
        .def(
            "rumble_pattern",
            [](PyEngine& e, const std::vector<std::tuple<float, float, int>>& steps, bool loop) {
                std::vector<runtime::Rumble::Step> v;
                for (auto& [low, high, ms] : steps) v.push_back({low, high, ms});
                std::string err;
                const bool can = e.get().rumble_pattern(std::move(v), loop, &err);
                if (!err.empty()) throw nb::value_error(("alia_engine: " + err).c_str());
                return can;
            },
            "steps"_a, "loop"_a = false,
            "Rumble steps [(low, high, ms)] one after the other (each at least 60 ms), replacing what was playing; "
            "loop: until replaced (rumble(0, 0, 0) stops). Presets: kit.rumble_hit() and others. Returns can_rumble.")
        .def_prop_rw("rumble_scale", [](PyEngine& e) { return e.get().rumble_state().scale(); },
                     [](PyEngine& e, float s) { e.get().rumble_state().set_scale(s); },
                     "The game's vibration strength setting, 0..1 (default 1), on every rumble.")
        .def_prop_ro("rumbling", [](PyEngine& e) { auto l = e.get().rumble_level(); return nb::make_tuple(l[0], l[1]); },
                     "(low, high): what the motors are asked for now, after rumble_scale ((0, 0): still). Also "
                     "headless, for tests and on-screen debugging.")
        .def_prop_ro("can_rumble", [](PyEngine& e) { return e.get().can_rumble(); },
                     "Whether the gamepad has motors.")
        .def_prop_ro("actions", [](nb::object self) { return PyActions{self}; }, "Named input actions (docs/api.md §7).")
        .def_prop_ro("audio", [](nb::object self) { return PyAudio{self}; }, "The mixer (docs/api.md §7).")
        .def_prop_ro("motion", [](nb::object self) { return PyMotion{self}; },
                     "The gamepad's motion sensors (docs/api.md §7).")
        .def_prop_ro("lens", [](nb::object self) { return PyLens{self}; }, "The handheld's camera (docs/camera.md); the view into the scene is world.camera.")
        .def(
            "particles",
            [](nb::object self, uint32_t mesh, nb::handle lifetime, nb::handle speed, std::array<float, 3> velocity,
               nb::handle size, nb::handle rotation, nb::handle spin, float gravity, float drag, uint32_t max_particles,
               bool local, const std::string& shape, float radius, float angle, nb::handle size_over_life,
               nb::handle fade_over_life, std::optional<int> tint, nb::handle tint_over_life, const std::string& ground, float bounce,
               render::Light light, bool ground_fog, const std::string& billboard) {
                using D = world::ParticleDef;
                D d;
                d.mesh = mesh;
                d.lifetime = range_of(lifetime);
                d.speed = range_of(speed);
                d.velocity = {velocity[0], velocity[1], velocity[2]};
                d.size = range_of(size);
                d.rotation = range_of(rotation);
                d.spin = range_of(spin);
                d.gravity = gravity;
                d.drag = drag;
                d.max_particles = max_particles;
                d.local = local;
                d.shape = choice<D::Shape>(shape, {{"point", D::Point}, {"sphere", D::Sphere}, {"hemisphere", D::Hemisphere},
                                                   {"cone", D::Cone}, {"ring", D::Ring}}, "shape");
                d.radius = radius;
                d.angle = angle;
                d.size_over_life = keys_of(size_over_life);
                d.fade_over_life = keys_of(fade_over_life);
                d.tint = colour_of(tint, "tint");
                d.tint_over_life = keys_of(tint_over_life);
                for (const world::Key& k : d.tint_over_life)
                    if (k.value < 0 || k.value > 31) throw nb::value_error("tint_over_life: palette indices 0..31");
                d.ground = choice<D::Ground>(ground, {{"through", D::Through}, {"stop", D::Stop}, {"bounce", D::Bounce}, {"die", D::Die}},
                                             "ground");
                d.bounce = bounce;
                d.light = light;
                d.ground_fog = ground_fog;
                d.billboard = billboard_of(billboard);
                return PyParticles{self, nb::cast<PyEngine&>(self).get().world().add_particles(std::move(d))};
            },
            "mesh"_a, "lifetime"_a = 1.0f, "speed"_a = 0.0f, "velocity"_a = std::array<float, 3>{0, 0, 0}, "size"_a = 1.0f,
            "rotation"_a = 0.0f, "spin"_a = 0.0f, "gravity"_a = 0.0f, "drag"_a = 0.0f, "max_particles"_a = 64u,
            "local"_a = false, "shape"_a = "point", "radius"_a = 0.0f, "angle"_a = 0.5f, "size_over_life"_a = nb::none(),
            "fade_over_life"_a = nb::none(), "tint"_a = nb::none(), "tint_over_life"_a = nb::none(), "ground"_a = "through",
            "bounce"_a = 0.4f, "light"_a = render::Light::Material, "ground_fog"_a = true, "billboard"_a = "none",
            "A particle template (docs/api.md §6). billboard 'full': each particle faces the view (a sprite: kit.sprite), "
            "its rotation turning it in the view plane. Ranges: a number or (lo, hi); curves: [(t, value)] over the life "
            "(t 0..1). shape: point, sphere, hemisphere, cone (angle around +Y), ring (radius, outwards); ground: "
            "through, stop, bounce, die (on the world's heightmap; world-space particles only).")
        .def("update_mesh", &PyEngine::update_mesh, "id"_a, "mesh"_a)
        .def("destroy_mesh", [](PyEngine& e, uint32_t id) { e.get().destroy_mesh(id); }, "id"_a)
        .def("load_rigs",
             [](nb::object self, nb::handle source) {
                 PyEngine& e = nb::cast<PyEngine&>(self);
                 std::map<std::string, uint32_t> rigs;
                 std::string err;
                 bool ok;
                 if (nb::isinstance<nb::bytes>(source)) {
                     auto b = nb::cast<nb::bytes>(source);
                     ok = e.get().load_rigs(std::vector<uint8_t>(reinterpret_cast<const uint8_t*>(b.data()),
                                                                 reinterpret_cast<const uint8_t*>(b.data()) + b.size()),
                                            &rigs, &err);
                 } else {
                     ok = e.get().load_rigs(nb::cast<std::string>(source), &rigs, &err);
                 }
                 if (!ok) throw std::runtime_error("alia_engine: " + err);
                 nb::dict out;
                 for (auto& [name, id] : rigs) out[name.c_str()] = PyRig{self, id};
                 return out;
             },
             "source"_a,
             "Every rig in a resource pack (a path, or the pack's bytes, e.g. alia_pack.PackWriter().bytes() for "
             "rigs made in code) -> {name: Rig}. Load the meshes they name first (load_pack).")
        .def("load_assets",
             [](nb::object self, nb::handle source) {
                 PyEngine& e = nb::cast<PyEngine&>(self);
                 runtime::Engine::Assets a;
                 std::string err;
                 bool ok;
                 if (nb::isinstance<nb::bytes>(source)) {
                     auto b = nb::cast<nb::bytes>(source);
                     const auto* p = reinterpret_cast<const uint8_t*>(b.data());
                     ok = e.get().load_assets(std::vector<uint8_t>(p, p + b.size()), &a, &err);
                 } else {
                     ok = e.get().load_assets(nb::cast<std::string>(source), &a, &err);
                 }
                 if (!ok) throw std::runtime_error("alia_engine: " + err);
                 PyAssets out;
                 for (auto& [name, id] : a.meshes) out.meshes[name.c_str()] = id;
                 for (auto& [name, id] : a.materials) out.materials[name.c_str()] = id;
                 for (auto& [name, id] : a.textures) out.textures[name.c_str()] = PyTexture{self, id};
                 for (auto& [name, id] : a.rigs) out.rigs[name.c_str()] = PyRig{self, id};
                 return out;
             },
             "source"_a,
             "Everything in a resource pack (a path as load_pack, or the pack's bytes) -> Assets: .meshes and "
             ".materials {name: id}, .textures {name: Texture}, .rigs {name: Rig}. Materials that name a texture "
             "come with it (docs/textures.md §4).")
        .def("load_pack",
             [](PyEngine& e, const std::string& path) {
                 std::map<std::string, uint32_t> meshes, materials;
                 std::string err;
                 if (!e.get().load_pack(path, &meshes, &materials, &err)) throw std::runtime_error("alia_engine: " + err);
                 return std::make_pair(meshes, materials);
             },
             "path"_a, "The meshes and materials in a resource pack -> ({mesh name: id}, {material name: id}); its "
             "textures are loaded too (materials come with theirs), its rigs aren't (load_rigs). load_assets gives "
             "everything. Paths as load_meshes.")
        .def("load_meshes",
             [](PyEngine& e, const std::string& path) {
                 std::map<std::string, uint32_t> out;
                 std::string err;
                 if (!e.get().load_meshes(path, &out, &err)) throw std::runtime_error("alia_engine: " + err);
                 return out;
             },
             "path"_a,
             "Every mesh in a resource pack (.apak, docs/formats.md) -> {name: mesh id}. A relative path is "
             "taken from the cart's content directory ($ALIA_CART_DIR/content), or the working directory.")
        .def("set_palette",
             [](PyEngine& e, const nb::bytes& rgb) { e.get().set_palette(view<uint8_t>(rgb, "palette")); },
             "rgb"_a, "Up to 32 RGB triples (bytes).")
        .def_prop_ro("frame", [](PyEngine& e) -> render::FrameDesc& { return e.get().frame(); },
                     nb::rv_policy::reference_internal, "This frame's camera, sky, fog and lights; kept between frames.")
        .def("draw",
             [](PyEngine& e, uint32_t mesh, const std::array<float, 12>& model, std::optional<int> tint, render::Light light,
                float fade, bool ground_fog, const std::string& billboard, float spin, nb::handle uv_rect) {
                 e.get().draw({mesh, model, colour_of(tint, "tint"), light, ground_fog, fade, billboard_of(billboard), spin, uv_rect_of(uv_rect)});
             },
             "mesh"_a, "model"_a, "tint"_a = nb::none(), "light"_a = render::Light::Material, "fade"_a = 0.0f,
             "ground_fog"_a = true, "billboard"_a = "none", "spin"_a = 0.0f, "uv_rect"_a = nb::none(),
             "Queue one mesh instance; model is a row-major 3x4 matrix (12 floats). tint, light (MATERIAL: the "
             "material's), fade and ground_fog (False wins over the material) override the materials.")
        .def("hud_rect",
             [](PyEngine& e, float x, float y, float w, float h, uint32_t color) { e.get().hud_rect(x, y, w, h, color); },
             "x"_a, "y"_a, "w"_a, "h"_a, "color"_a, "Filled rectangle in scene pixels; color is 0xRRGGBBAA.")
        .def("hud_text",
             [](PyEngine& e, float x, float y, std::string text, uint32_t color, float scale, uint32_t shadow) {
                 e.get().hud_text(x, y, std::move(text), color, scale, shadow);
             },
             "x"_a, "y"_a, "text"_a, "color"_a = 0xFFFFFFFFu, "scale"_a = 1.0f, "shadow"_a = 0u,
             "5x7 text (ASCII), 6 * scale pixels per character; shadow: 0xRRGGBBAA drop shadow, 0 for none.")
        .def("load_texture",
             [](nb::object self, nb::handle source, int max_size, const std::string& filter, const std::string& wrap, bool mipmaps) {
                 PyEngine& e = nb::cast<PyEngine&>(self);
                 std::string err;
                 uint32_t id = e.get().load_texture(image_source(source), max_size, texture_options(filter, wrap, mipmaps), &err);
                 if (!id) throw std::runtime_error("alia_engine: " + err);
                 return PyTexture{self, id};
             },
             "source"_a, "max_size"_a = 2048, "filter"_a = "nearest", "wrap"_a = "clamp", "mipmaps"_a = false,
             "A PNG or JPEG: a path in the cart's content/, or bytes (ae.save.read(...)). Bigger than max_size "
             "(the longer side, at most 2048): scaled down. filter: 'nearest' (sharp pixels) or 'linear' (photos); wrap: "
             "'clamp' or 'repeat' (tiles on a mesh: ground, walls); mipmaps: no shimmer where it's seen small (a "
             "tiled floor far away), a third more memory.")
        .def("load_texture_async",
             [](nb::object self, nb::handle source, int max_size, const std::string& filter, const std::string& wrap, bool mipmaps) {
                 PyEngine& e = nb::cast<PyEngine&>(self);
                 return PyTexture{self, e.get().load_texture_async(image_source(source), max_size,
                                                                   texture_options(filter, wrap, mipmaps))};
             },
             "source"_a, "max_size"_a = 2048, "filter"_a = "nearest", "wrap"_a = "clamp", "mipmaps"_a = false,
             "As load_texture, decoded on another thread (a big photo takes about a second on the handheld): "
             "the Texture is .done after a few frames, then .ready or .error.")
        .def("create_texture",
             [](nb::object self, int w, int h, const nb::bytes& rgba, const std::string& filter, const std::string& wrap, bool mipmaps) {
                 PyEngine& e = nb::cast<PyEngine&>(self);
                 if (rgba.size() != size_t(w) * size_t(h) * 4) throw nb::value_error("rgba: width * height * 4 bytes");
                 std::string err;
                 uint32_t id = e.get().create_texture(w, h, reinterpret_cast<const uint8_t*>(rgba.data()),
                                                      texture_options(filter, wrap, mipmaps), &err);
                 if (!id) throw nb::value_error(err.c_str());
                 return PyTexture{self, id};
             },
             "width"_a, "height"_a, "rgba"_a, "filter"_a = "nearest", "wrap"_a = "clamp", "mipmaps"_a = false,
             "A texture from RGBA8 bytes, top row first. wrap 'repeat': it tiles where a mesh's uv goes past 0..1; "
             "mipmaps as load_texture (made again after each update).")
        .def("hud_image",
             [](PyEngine& e, PyTexture& t, float x, float y, float w, float h, bool fit, uint32_t color,
                std::optional<std::array<float, 4>> src) {
                 e.get().hud_image(t.id, x, y, w, h, fit, color, src.value_or(std::array<float, 4>{0, 0, 1, 1}));
             },
             "texture"_a, "x"_a, "y"_a, "w"_a, "h"_a, "fit"_a = false, "color"_a = 0xFFFFFFFFu, "src"_a = nb::none(),
             "A texture in a box, scene pixels: cropped to fill it, or with fit all of it, centred; color multiplies "
             "it; src=(u0, v0, u1, v1) draws only that part (0..1, top-left origin). Nothing until it's loaded.")
        .def("hud_lens",
             [](PyEngine& e, float x, float y, float w, float h, bool fit, uint32_t color) {
                 e.get().hud_lens(x, y, w, h, fit, color);
             },
             "x"_a, "y"_a, "w"_a, "h"_a, "fit"_a = false, "color"_a = 0xFFFFFFFFu,
             "The camera's image in a box, scene pixels: cropped to fill it, or with fit all of it, centred; color "
             "multiplies it. Black until there is an image.")
        .def("end_frame", [](PyEngine& e) { e.get().end_frame(); }, "Render the draw list and present it.")
        .def(
            "finish",
            [](PyEngine& e) {
                nb::gil_scoped_release unlocked;
                e.get().finish();
            },
            "Wait until the GPU has finished every frame so far (benchmarks: N frames, then finish(), then the clock; "
            "a game never needs it).")
        .def("screenshot",
             [](PyEngine& e, const std::string& path, bool scene_only) {
                 std::string err;
                 if (!e.get().screenshot(path, scene_only, &err)) throw std::runtime_error(err);
             },
             "path"_a, "scene_only"_a = false)
        .def_prop_ro("scene_size", [](PyEngine& e) { return std::pair{e.get().scene_width(), e.get().scene_height()}; })
        .def_prop_ro("stats",
                     [](PyEngine& e) {
                         const auto& s = e.get().stats();
                         const auto& t = e.get().timing();
                         nb::dict d;
                         d["instances"] = s.instances;
                         d["culled"] = s.culled;
                         d["triangles"] = s.triangles;
                         d["draws"] = s.draws;
                         d["texture_kb"] = e.get().texture_bytes() / 1024;
                         d["cpu_ms"] = t.cpu_ms;
                         d["frame_ms"] = t.frame_ms;
                         d["submit_ms"] = t.submit_ms;
                         d["present_ms"] = t.present_ms;
                         return d;
                     })
        .def("describe", [](PyEngine& e) { return e.get().describe(); })
        .def_prop_ro("world", [](nb::object self) { return PyWorld{self}; }, "The world (docs/api.md §3).")
        .def("close", [](PyEngine& e) { e.e_.close(); });
}
