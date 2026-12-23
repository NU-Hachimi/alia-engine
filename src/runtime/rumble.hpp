// The gamepad's motors over time (docs/api.md §7): one-shot rumbles and patterns, the game's scale, and what to
// send to the device when. Pure (the engine passes the time and sends the commands), so tests drive it directly.
//
// The Alia Pad's two motors are coin ERMs behind the system's input daemon (alia-pad devkit/docs/runtime.md §3):
// low drives the left one, high the right; the system maps any non-zero strength onto 25..100% (no dead zone to make
// up for here) and only rumbles while the game is in front. An ERM takes ~50 ms to spin up and every change is a
// message on the controller's serial link, so commands go out only when the strength changes, at most every
// kMinChange, and a pattern's steps are at least kMinStep. Each command lasts kWindow at most and is renewed while
// wanted: if the game hangs or dies, the motors stop by themselves within kWindow.
#pragma once

#include <array>
#include <optional>
#include <string>
#include <vector>

namespace alia::runtime {

class Rumble {
public:
    struct Step {
        float low = 0, high = 0;  // 0..1 (clamped)
        int ms = 0;               // at least kMinStep
    };
    struct Command {
        float low, high;  // after the scale; 0, 0: stop
        int ms;           // how long the device keeps it (0 with a stop)
    };
    static constexpr double kMinStep = 0.060;    // s: a pattern's shortest step (shorter isn't felt)
    static constexpr double kMinChange = 0.033;  // s: at most ~30 changes a second
    static constexpr double kWindow = 0.5;       // s: one command's longest duration (renewed while wanted)
    static constexpr double kRenew = 0.15;       // s: renewed this long before its window ends
    static constexpr size_t kMaxSteps = 256;

    // low, high for ms from now, replacing whatever was playing; ms <= 0 or both 0: stop.
    void set(float low, float high, int ms, double now);
    // Steps one after the other from now (loop: again and again until replaced), replacing whatever was playing.
    // False (and error) for no steps, too many, or one shorter than kMinStep; nothing changes then.
    bool pattern(std::vector<Step> steps, bool loop, double now, std::string* error);
    void stop() { steps_.clear(); }  // the next update sends the stop
    // The game's own strength setting, 0..1 (clamped), on everything (the system's volume-like setting is separate).
    void set_scale(float s);
    float scale() const { return scale_; }

    // What the motors are asked for now: after the scale, in steps of 1/64.
    std::array<float, 2> level(double now) const;
    // Whether a rumble or pattern is still playing.
    bool playing(double now) const;
    // What to send now, if anything: the strength changed (sent at most every kMinChange), or the window is ending.
    std::optional<Command> update(double now);
    // The motors' state isn't known any more (the cart was frozen, the system stopped them): send again.
    void resync() { sent_ = {-1, -1}; }

private:
    double end() const;  // when the request ends (infinity for a loop)
    void replaced();
    std::vector<Step> steps_;
    bool loop_ = false;
    double start_ = 0, total_ = 0;
    float scale_ = 1;
    std::array<float, 2> sent_{0, 0};
    double last_send_ = -1e9, window_end_ = -1e9;
};

}  // namespace alia::runtime
