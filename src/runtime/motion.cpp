#include "runtime/motion.hpp"

#include "core/log.hpp"

namespace alia::runtime {

void Motion::set_enabled(bool on) {
    if (on == enabled_) return;
    enabled_ = on;
    if (!on) close();
    next_try_ = 0;
}

void Motion::close() {
    dev_.close();
    pad_.clear();
    step_.clear();
    accel_ = gyro_ = turn_ = {};
    fed_ = false;
}

void Motion::feed(const Vec3& accel, const Vec3& gyro, double dt) {
    if (!enabled_) return;
    platform::MotionSample s;
    fed_t_ += dt > 0 ? dt : 0;
    s.t = fed_t_;
    s.dt = dt > 0 && dt <= platform::kMotionGap ? dt : 0;
    s.accel = accel;
    s.gyro = gyro;
    fed_ = true;
    add(s);
    recompute();
}

void Motion::poll(const std::string& gamepad_path, double now) {
    if (!enabled_) return;
    if (dev_.running() && gamepad_path != pad_) dev_.close();  // another gamepad (or none) now
    if (!dev_.running() && !gamepad_path.empty() && (gamepad_path != pad_ || now >= next_try_)) {
        std::string why;
        const bool was = !pad_.empty();
        pad_ = gamepad_path;
        if (dev_.open(gamepad_path, &why)) ALIA_INFO("motion sensors: %s", dev_.path().c_str());
        else if (!was) ALIA_INFO("no motion sensors: %s", why.c_str());
        next_try_ = now + 1.0;
    }
    if (gamepad_path.empty()) pad_.clear();
    incoming_.clear();
    dev_.drain(&incoming_);
    ingest(incoming_, now);
}

void Motion::ingest(const std::vector<platform::MotionSample>& samples, double now) {
    if (!enabled_) return;
    bool stale_before = false;
    for (platform::MotionSample s : samples) {
        if (now - s.host > kStale) {  // waited too long (frozen, stalled): not part of this step
            stale_before = true;
            continue;
        }
        if (stale_before) s.dt = 0, stale_before = false;  // its interval reaches back into the dropped ones
        add(s);
    }
    recompute();
}

void Motion::add(const platform::MotionSample& s) {
    if (step_.size() >= 64) step_.erase(step_.begin());  // many steps without end_step (a tool that never steps)
    step_.push_back(s);
}

void Motion::end_step() {
    step_.clear();
    recompute();
}

void Motion::recompute() {
    turn_ = {};
    if (step_.empty()) return;  // accel and gyro keep the last step's
    Vec3 a{}, g{};
    for (const platform::MotionSample& s : step_)
        for (int i = 0; i < 3; i++) {
            a[i] += s.accel[i];
            g[i] += s.gyro[i];
            turn_[i] += float(s.gyro[i] * s.dt);
        }
    for (int i = 0; i < 3; i++) {
        accel_[i] = a[i] / float(step_.size());
        gyro_[i] = g[i] / float(step_.size());
    }
}

}  // namespace alia::runtime
