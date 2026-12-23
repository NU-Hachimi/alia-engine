// L6: the gamepad's motion sensors as a game reads them (docs/api.md §7, e.motion).
//
// Off until the game turns it on (enabled): only then is the device opened. Readings belong to the logic step:
// the samples that arrived since the last step, their mean (accel, gyro) and the rotation over them (turn,
// integrated sample by sample on the device's clock, so gyro aiming doesn't depend on the frame rate). A step that
// got no sample keeps the last accel and gyro and turns by 0.
//
// Stale samples are dropped: ones that waited longer than kStale before the engine saw them (the cart was frozen,
// or a long stall), and the rotation across a gap in the device's clock (platform::kMotionGap). So a resumed game
// doesn't jump by what the player did on the pause screen.
#pragma once

#include <array>
#include <string>
#include <vector>

#include "platform/motion.hpp"

namespace alia::runtime {

class Motion {
public:
    using Vec3 = std::array<float, 3>;
    static constexpr double kStale = 0.25;  // s (the runtime's pause gap)

    bool available() const { return dev_.running() || fed_; }
    bool enabled() const { return enabled_; }
    void set_enabled(bool on);
    const Vec3& accel() const { return accel_; }  // m/s², the gamepad's frame (+X right, +Y out of the screen, +Z to the player)
    const Vec3& gyro() const { return gyro_; }    // rad/s, right-handed about those axes
    const Vec3& turn() const { return turn_; }    // rad turned about each axis during this step
    const std::vector<platform::MotionSample>& samples() const { return step_; }
    // A sample as if from the device (tests, headless runs): dt s after the previous one. Ignored while disabled.
    void feed(const Vec3& accel, const Vec3& gyro, double dt);

    // The engine: once a frame, with the gamepad's evdev node ("" for none) and CLOCK_MONOTONIC seconds. Opens
    // (or retries, at most once a second) and takes the device's new samples into this step.
    void poll(const std::string& gamepad_path, double now);
    // What poll() does with the device's samples (tests give their own): drops the stale ones, adds the rest.
    void ingest(const std::vector<platform::MotionSample>& samples, double now);
    // The runtime, after each logic step (and poll() without carry): the next step starts empty.
    void end_step();
    void close();

private:
    void add(const platform::MotionSample& s);
    void recompute();
    bool enabled_ = false, fed_ = false;
    platform::MotionDevice dev_;
    std::string pad_;        // the gamepad the device was looked up for
    double next_try_ = 0;    // when to look again after a failed open
    double fed_t_ = 0;       // feed()'s clock
    std::vector<platform::MotionSample> step_, incoming_;
    Vec3 accel_{}, gyro_{}, turn_{};
};

}  // namespace alia::runtime
