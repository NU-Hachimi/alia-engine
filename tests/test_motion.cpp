// Motion sensors (platform/motion.hpp, runtime/motion.hpp): evdev events to samples (units, the device's clock and
// its wrap, SYN_DROPPED, gaps), and the per-step readings (mean, turn, stale samples after a freeze). On an Alia Pad
// (tools/board-deploy.sh) it also reads the real sensors for a second, paired by phys with the built-in gamepad:
// read-only, it neither grabs the devices nor takes the screen. Elsewhere that part is skipped.
#include <cmath>
#include <cstdio>
#include <string>
#include <thread>
#include <vector>

#ifdef __linux__
#include <dirent.h>
#include <fcntl.h>
#include <linux/input.h>
#include <sys/ioctl.h>
#include <unistd.h>
#endif

#include "platform/motion.hpp"
#include "runtime/motion.hpp"

using namespace alia;

namespace {

int failures = 0;

void check(bool ok, const char* what) {
    std::printf("%s %s\n", ok ? "ok  " : "FAIL", what);
    if (!ok) failures++;
}

bool near(double a, double b, double eps = 1e-4) { return std::fabs(a - b) <= eps; }

constexpr uint16_t kSyn = 0, kAbs = 3, kMsc = 4;
constexpr uint16_t kReport = 0, kDropped = 3, kTimestamp = 5;
constexpr uint16_t kX = 0, kRz = 5;
const std::array<int, 6> kRes = {8192, 8192, 8192, 1000, 1000, 1000};  // Alia Pad's: counts per g, m°/s

// One report: the axes given (code, value), the device's µs tick, then SYN_REPORT. Returns whether a sample came.
bool report(platform::MotionDecoder& d, std::vector<std::pair<uint16_t, int>> axes, uint32_t tick, double kernel,
            platform::MotionSample* s) {
    for (auto [c, v] : axes) d.feed(kAbs, c, v, kernel, s);
    d.feed(kMsc, kTimestamp, int32_t(tick), kernel, s);
    return d.feed(kSyn, kReport, 0, kernel, s);
}

void decoder() {
    platform::MotionDecoder d;
    d.reset(kRes, {0, 8192, 0, 0, 0, 0});  // lying flat: +1 g on y
    platform::MotionSample s;
    check(report(d, {}, 1000, 5.0, &s), "a sample at each SYN_REPORT");
    check(near(s.accel[1], 9.80665) && near(s.accel[0], 0) && s.dt == 0 && near(s.host, 5.0),
          "values from EVIOCGABS persist; 8192 counts = 1 g; the first sample has dt 0");
    check(report(d, {{kRz, 90000}}, 11000, 5.01, &s), "second sample");
    check(near(s.gyro[2], 90 * M_PI / 180) && near(s.accel[1], 9.80665), "gyro m°/s -> rad/s; unchanged axes kept");
    check(near(s.dt, 0.010) && near(s.t, 0.010), "dt from the device's µs clock");

    // The 32-bit tick wraps: still +10 ms.
    d.reset(kRes, {});
    report(d, {}, 0xFFFFF000u, 1.0, &s);
    report(d, {}, 0xFFFFF000u + 10000u, 1.01, &s);
    check(near(s.dt, 0.010), "the tick's 32-bit wrap");

    // A gap breaks the run.
    report(d, {}, 0xFFFFF000u + 10000u + 500000u, 1.51, &s);
    check(s.dt == 0 && near(s.t, 0.51), "a gap over 100 ms: dt 0 (t still counts it)");

    // SYN_DROPPED: events until the next SYN_REPORT are ignored, nothing comes out until resync.
    d.feed(kSyn, kDropped, 0, 2.0, &s);
    bool got = d.feed(kAbs, kX, 4096, 2.0, &s);
    got = d.feed(kSyn, kReport, 0, 2.0, &s) || got;
    check(!got && d.dropping(), "after SYN_DROPPED: nothing until the next report, then resync");
    d.resync({4096, 0, 0, 0, 0, 0});
    check(report(d, {}, 0xFFFFF000u + 520000u, 2.01, &s) && s.dt == 0 && near(s.accel[0], 9.80665 / 2),
          "after resync: the device's values, and a new run (dt 0)");

    // Without MSC_TIMESTAMP: the kernel's time.
    d.reset(kRes, {});
    d.feed(kSyn, kReport, 0, 3.0, &s);
    d.feed(kSyn, kReport, 0, 3.008, &s);
    check(near(s.dt, 0.008), "no timestamp: the kernel's report times");
}

platform::MotionSample sample(double host, double dt, float gyro_z, float accel_y = 9.8f) {
    platform::MotionSample s;
    s.host = host;
    s.dt = dt;
    s.gyro = {0, 0, gyro_z};
    s.accel = {0, accel_y, 0};
    return s;
}

void readings() {
    runtime::Motion m;
    m.feed({0, 9.8f, 0}, {0, 0, 1}, 0.01);
    check(!m.available() && m.samples().empty(), "disabled: feed ignored, not available");
    m.set_enabled(true);
    m.feed({0, 9.0f, 0}, {0, 0, 1.0f}, 0.01);
    m.feed({0, 10.0f, 0}, {0, 0, 3.0f}, 0.01);
    check(m.available() && m.samples().size() == 2, "fed samples belong to this step");
    check(near(m.accel()[1], 9.5) && near(m.gyro()[2], 2.0), "accel and gyro: the step's mean");
    check(near(m.turn()[2], 0.04), "turn: each sample's rate times its own dt");
    m.end_step();
    check(m.samples().empty() && m.turn()[2] == 0 && near(m.gyro()[2], 2.0),
          "a step without samples: turn 0, accel and gyro kept");

    // From the device: samples that waited more than kStale (the cart was frozen) are dropped, and the first one
    // after them doesn't integrate back across the gap.
    m.end_step();
    const double now = 100;
    m.ingest({sample(now - 5, 0.01, 50), sample(now - 4.99, 0.01, 50), sample(now - 0.02, 0.01, 2),
              sample(now - 0.01, 0.01, 2)},
             now);
    check(m.samples().size() == 2, "stale samples dropped");
    check(near(m.turn()[2], 0.02), "the first fresh one after them: dt 0 (no jump on resume)");
    m.end_step();
    m.ingest({sample(now + 0.005, 0.01, 1), sample(now + 0.015, 0.01, 1)}, now + 0.02);
    check(near(m.turn()[2], 0.02), "fresh samples integrate normally");

    m.set_enabled(false);
    check(!m.available() && m.turn()[2] == 0 && m.accel()[1] == 0, "disabled: zero again");
}

// The built-in gamepad's evdev node, by name; "" when there is none (or it can't be read).
std::string alia_gamepad() {
#ifdef __linux__
    DIR* dir = opendir("/dev/input");
    if (!dir) return {};
    std::string found;
    while (dirent* d = readdir(dir)) {
        if (std::string(d->d_name).rfind("event", 0) != 0) continue;
        const std::string p = std::string("/dev/input/") + d->d_name;
        int fd = open(p.c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        if (fd < 0) continue;
        char name[256] = {};
        ioctl(fd, EVIOCGNAME(sizeof(name) - 1), name);
        close(fd);
        if (std::string(name) == "Alia Pad Gamepad") {
            found = p;
            break;
        }
    }
    closedir(dir);
    return found;
#else
    return {};
#endif
}

void device() {
    const std::string pad = alia_gamepad();
    if (pad.empty()) {
        std::printf("skip the real sensors: no Alia Pad Gamepad here\n");
        return;
    }
    platform::MotionDevice dev;
    std::string why;
    const bool opened = dev.open(pad, &why);
    check(opened, ("the motion device paired with " + pad + " by phys" + (opened ? "" : ": " + why)).c_str());
    if (!opened) return;
    std::printf("     motion device: %s\n", dev.path().c_str());
    std::this_thread::sleep_for(std::chrono::milliseconds(1000));
    std::vector<platform::MotionSample> got;
    dev.drain(&got);
    check(got.size() >= 80 && got.size() <= 120, ("about 100 samples a second (" + std::to_string(got.size()) + ")").c_str());
    if (got.size() < 2) return;
    double g = 0, dt = 0;
    int runs = 0;
    for (const auto& s : got) {
        g += std::sqrt(s.accel[0] * s.accel[0] + s.accel[1] * s.accel[1] + s.accel[2] * s.accel[2]);
        dt += s.dt;
        runs += s.dt == 0;
    }
    g /= got.size() * 9.80665;
    dt /= got.size() - runs;
    const auto& l = got.back();
    std::printf("     last: accel %+.2f %+.2f %+.2f m/s2  gyro %+.3f %+.3f %+.3f rad/s; |a| %.3f g, dt %.2f ms\n",
                l.accel[0], l.accel[1], l.accel[2], l.gyro[0], l.gyro[1], l.gyro[2], g, dt * 1000);
    check(g > 0.7 && g < 1.3, "|accel| near 1 g (the sensor's scale isn't calibrated: about 0.92 g)");
    check(dt > 0.008 && dt < 0.012, "dt about 10 ms on the device's clock");
    check(runs == 1, "one run: no gaps, no dropped events");
}

}  // namespace

int main() {
    decoder();
    readings();
    device();
    std::printf("%s\n", failures ? "FAILED" : "all passed");
    return failures ? 1 : 0;
}
