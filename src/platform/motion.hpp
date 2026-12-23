// L1: the gamepad's motion sensors (accelerometer + gyroscope), read straight from evdev.
//
// The platform's contract (the Alia Pad cart docs, "motion sensors"): every gamepad with motion sensors has a
// second evdev device with INPUT_PROP_ACCELEROMETER and the same phys (EVIOCGPHYS) as the gamepad. SDL pairs them
// by uniq instead, which the system's virtual devices can't set, so SDL's own sensor API gets nothing.
//   axes   — the gamepad's frame: +X right, +Y out of the screen's face, +Z towards the player
//   accel  — ABS_X/Y/Z, `resolution` counts per g
//   gyro   — ABS_RX/RY/RZ, `resolution` counts per degree per second, right-handed; the system removes the bias
//   time   — MSC_TIMESTAMP in µs on the device's clock, wrapping at 32 bits; about 100 frames a second
// A reader thread drains the device (so a slow frame doesn't overflow the kernel's small buffer); the engine takes
// the samples with drain() once a frame.
#pragma once

#include <array>
#include <atomic>
#include <cstdint>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

namespace alia::platform {

struct MotionSample {
    double t = 0;                       // s on the device's clock (from its first sample; only differences matter)
    double dt = 0;                      // s since the previous sample; 0 after a gap (> kMotionGap) or dropped events
    double host = 0;                    // s, CLOCK_MONOTONIC, when the system delivered it (spotting stale samples)
    std::array<float, 3> accel{};       // m/s²
    std::array<float, 3> gyro{};        // rad/s
};

constexpr double kMotionGap = 0.1;  // s between two samples that breaks the run: the second one isn't integrated

// Turns evdev events into samples: the pure part of the reader, so tests can feed it events. ABS values persist
// (evdev only sends the ones that changed); a sample comes out at each SYN_REPORT.
class MotionDecoder {
public:
    // Counts per g and per °/s for the six axes (accel x y z, gyro x y z) and their values now (EVIOCGABS).
    void reset(const std::array<int, 6>& resolution, const std::array<int, 6>& value);
    // One event (type, code, value, its kernel time in s). True when it completed a sample (in *out).
    bool feed(uint16_t type, uint16_t code, int32_t value, double time, MotionSample* out);
    // After SYN_DROPPED: the values read again from the device; the next sample starts a new run.
    void resync(const std::array<int, 6>& value);
    bool dropping() const { return dropping_; }

private:
    std::array<int, 6> res_{1, 1, 1, 1, 1, 1};
    std::array<int, 6> raw_{};
    bool have_prev_ = false, dropping_ = false, gap_ = true, tick_seen_ = false, prev_tick_seen_ = false;
    uint32_t tick_ = 0, prev_tick_ = 0;
    double t_ = 0, prev_kernel_ = 0;
};

class MotionDevice {
public:
    MotionDevice() = default;
    MotionDevice(const MotionDevice&) = delete;
    MotionDevice& operator=(const MotionDevice&) = delete;
    ~MotionDevice() { close(); }

    // Finds the motion device that belongs to the gamepad at `gamepad_path` (/dev/input/eventN) and starts
    // reading it. False (with why) when there is none, or it can't be opened.
    bool open(const std::string& gamepad_path, std::string* why);
    void close();
    // Open and still there (false once the device went away; open() again).
    bool running() const { return fd_ >= 0 && !failed_.load(); }
    const std::string& path() const { return path_; }
    // The samples read since the last drain, oldest first (at most kQueue: older ones are dropped).
    void drain(std::vector<MotionSample>* out);

private:
    static constexpr size_t kQueue = 256;
    void loop();
    int fd_ = -1, wake_[2] = {-1, -1};
    std::string path_;
    std::thread thread_;
    std::atomic<bool> failed_{false};
    std::mutex mu_;
    std::vector<MotionSample> queue_;
    MotionDecoder dec_;
};

}  // namespace alia::platform
