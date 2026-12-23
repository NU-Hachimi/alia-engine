#include "runtime/rumble.hpp"

#include <algorithm>
#include <cmath>
#include <limits>

namespace alia::runtime {

namespace {
float clamp01(float v) { return std::isfinite(v) ? std::clamp(v, 0.0f, 1.0f) : 0.0f; }
float quantize(float v) { return std::round(clamp01(v) * 64.0f) / 64.0f; }
}  // namespace

void Rumble::set(float low, float high, int ms, double now) {
    steps_.clear();
    low = clamp01(low), high = clamp01(high);
    if (ms <= 0 || (low == 0 && high == 0)) return;
    steps_.push_back({low, high, ms});
    loop_ = false;
    start_ = now;
    total_ = ms / 1000.0;
    replaced();
}

bool Rumble::pattern(std::vector<Step> steps, bool loop, double now, std::string* error) {
    if (steps.empty() || steps.size() > kMaxSteps) {
        if (error) *error = "rumble_pattern: 1 to 256 steps (low, high, ms)";
        return false;
    }
    double total = 0;
    for (Step& s : steps) {
        if (s.ms < int(kMinStep * 1000 + 0.5)) {
            if (error) *error = "rumble_pattern: each step at least 60 ms (an ERM motor takes ~50 ms to spin up)";
            return false;
        }
        s.low = clamp01(s.low), s.high = clamp01(s.high);
        total += s.ms / 1000.0;
    }
    steps_ = std::move(steps);
    loop_ = loop;
    start_ = now;
    total_ = total;
    replaced();
    return true;
}

void Rumble::replaced() {
    if (window_end_ > end()) window_end_ = -1e9;  // the device was told to go on longer than this one lasts: tell it again
}

void Rumble::set_scale(float s) { scale_ = clamp01(s); }

double Rumble::end() const {
    if (steps_.empty()) return -std::numeric_limits<double>::infinity();
    return loop_ ? std::numeric_limits<double>::infinity() : start_ + total_;
}

bool Rumble::playing(double now) const { return now < end(); }

std::array<float, 2> Rumble::level(double now) const {
    if (!playing(now) || now < start_) return {0, 0};
    double t = now - start_;
    if (loop_) t = std::fmod(t, total_);
    for (const Step& s : steps_) {
        const double d = s.ms / 1000.0;
        if (t < d) return {quantize(s.low * scale_), quantize(s.high * scale_)};
        t -= d;
    }
    return {0, 0};
}

std::optional<Rumble::Command> Rumble::update(double now) {
    const std::array<float, 2> want = level(now);
    const bool on = want[0] > 0 || want[1] > 0;
    if (want != sent_) {
        if (now - last_send_ < kMinChange) return std::nullopt;  // the next poll after the limit sends it
    } else if (!on || window_end_ >= end() || now < window_end_ - kRenew || now - last_send_ < 2 * kMinChange) {
        // already sent: nothing to renew (stopped, the window lasts to the end, or still has time), or renewed just now
        // (a game calling rumble(..., 100) every frame renews at most every 2 kMinChange, not every frame)
        return std::nullopt;
    }
    sent_ = want;
    last_send_ = now;
    if (!on) {
        window_end_ = now;
        return Command{0, 0, 0};
    }
    // The window: kWindow at most, and no further than the request's end (so the motors stop on time by themselves).
    window_end_ = std::min(now + kWindow, end());
    return Command{want[0], want[1], std::max(1, int(std::ceil((window_end_ - now) * 1000)))};
}

}  // namespace alia::runtime
