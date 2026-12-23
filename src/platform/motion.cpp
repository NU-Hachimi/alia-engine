#include "platform/motion.hpp"

#ifdef __linux__
#include <dirent.h>
#include <fcntl.h>
#include <linux/input.h>
#include <poll.h>
#include <sys/ioctl.h>
#include <unistd.h>

#include <cerrno>
#include <climits>
#include <cstdlib>
#include <cstring>
#include <ctime>
#endif

namespace alia::platform {

namespace {
constexpr double kGravity = 9.80665;  // m/s² per g (SDL's SDL_STANDARD_GRAVITY)
constexpr double kDegToRad = 3.14159265358979323846 / 180.0;
}  // namespace

// ---- decoder (portable: the event codes are evdev's, written out so tests build anywhere) ----

namespace ev {
constexpr uint16_t kSyn = 0x00, kAbs = 0x03, kMsc = 0x04;
constexpr uint16_t kSynReport = 0, kSynDropped = 3;
constexpr uint16_t kAbsRx = 0x03;
constexpr uint16_t kMscTimestamp = 0x05;
}  // namespace ev

void MotionDecoder::reset(const std::array<int, 6>& resolution, const std::array<int, 6>& value) {
    res_ = resolution;
    raw_ = value;
    have_prev_ = dropping_ = tick_seen_ = false;
    gap_ = true;
    t_ = 0;
}

void MotionDecoder::resync(const std::array<int, 6>& value) {
    raw_ = value;
    dropping_ = false;
    gap_ = true;
}

bool MotionDecoder::feed(uint16_t type, uint16_t code, int32_t value, double time, MotionSample* out) {
    if (type == ev::kSyn && code == ev::kSynDropped) {
        dropping_ = true;  // everything up to the next SYN_REPORT is incomplete; then resync()
        return false;
    }
    if (dropping_) return false;
    if (type == ev::kAbs && code <= ev::kAbsRx + 2) {
        raw_[code] = value;  // ABS_X Y Z RX RY RZ are 0..5
        return false;
    }
    if (type == ev::kMsc && code == ev::kMscTimestamp) {
        tick_ = uint32_t(value);
        tick_seen_ = true;
        return false;
    }
    if (type != ev::kSyn || code != ev::kSynReport) return false;

    const double prev_t = t_;
    if (have_prev_) {
        // The device's own clock when it sends one (32-bit µs: the unsigned difference survives the wrap), else
        // the kernel's time of the report.
        if (tick_seen_ && prev_tick_seen_) t_ += double(uint32_t(tick_ - prev_tick_)) * 1e-6;
        else t_ += time - prev_kernel_;
    }
    double dt = have_prev_ ? t_ - prev_t : 0;
    if (gap_ || !(dt > 0) || dt > kMotionGap) dt = 0;
    prev_tick_ = tick_;
    prev_tick_seen_ = tick_seen_;
    tick_seen_ = false;
    prev_kernel_ = time;
    have_prev_ = true;
    gap_ = false;

    out->t = t_;
    out->dt = dt;
    out->host = time;
    for (int i = 0; i < 3; i++) {
        out->accel[i] = float(raw_[i] * kGravity / (res_[i] > 0 ? res_[i] : 1));
        out->gyro[i] = float(raw_[3 + i] * kDegToRad / (res_[3 + i] > 0 ? res_[3 + i] : 1));
    }
    return true;
}

// ---- the device ----

#ifdef __linux__
namespace {

bool test_bit(const unsigned long* bits, int n) {
    return (bits[n / (8 * sizeof(long))] >> (n % (8 * sizeof(long)))) & 1;
}

std::string phys_of(int fd) {
    char buf[256] = {};
    if (ioctl(fd, EVIOCGPHYS(sizeof(buf) - 1), buf) < 0) return {};
    return buf;
}

bool read_axes(int fd, std::array<int, 6>* res, std::array<int, 6>* value) {
    constexpr int codes[6] = {ABS_X, ABS_Y, ABS_Z, ABS_RX, ABS_RY, ABS_RZ};
    for (int i = 0; i < 6; i++) {
        input_absinfo info{};
        if (ioctl(fd, EVIOCGABS(codes[i]), &info) < 0) return false;
        if (res) (*res)[i] = info.resolution;
        (*value)[i] = info.value;
    }
    return true;
}

std::string real(const std::string& p) {
    char buf[PATH_MAX];
    return realpath(p.c_str(), buf) ? std::string(buf) : p;
}

}  // namespace

bool MotionDevice::open(const std::string& gamepad_path, std::string* why) {
    close();
    failed_ = false;
    std::string phys;
    {
        int fd = ::open(gamepad_path.c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        if (fd < 0) return *why = gamepad_path + ": " + std::strerror(errno), false;
        phys = phys_of(fd);
        ::close(fd);
    }
    if (phys.empty()) return *why = "the gamepad (" + gamepad_path + ") has no phys to pair a motion device by", false;

    const std::string pad = real(gamepad_path);
    DIR* dir = opendir("/dev/input");
    if (!dir) return *why = std::string("/dev/input: ") + std::strerror(errno), false;
    std::string found;
    std::array<int, 6> res{}, value{};
    while (dirent* d = readdir(dir)) {
        if (std::strncmp(d->d_name, "event", 5) != 0) continue;
        const std::string p = std::string("/dev/input/") + d->d_name;
        if (real(p) == pad) continue;
        int fd = ::open(p.c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        if (fd < 0) continue;
        unsigned long props[(INPUT_PROP_CNT + 8 * sizeof(long) - 1) / (8 * sizeof(long))] = {};
        unsigned long abs[(ABS_CNT + 8 * sizeof(long) - 1) / (8 * sizeof(long))] = {};
        bool ok = ioctl(fd, EVIOCGPROP(sizeof(props)), props) >= 0 && test_bit(props, INPUT_PROP_ACCELEROMETER) &&
                  phys_of(fd) == phys && ioctl(fd, EVIOCGBIT(EV_ABS, sizeof(abs)), abs) >= 0;
        for (int c : {ABS_X, ABS_Y, ABS_Z, ABS_RX, ABS_RY, ABS_RZ}) ok = ok && test_bit(abs, c);
        ok = ok && read_axes(fd, &res, &value);
        for (int r : res) ok = ok && r > 0;
        if (!ok) {
            ::close(fd);
            continue;
        }
        fd_ = fd;
        found = p;
        break;
    }
    closedir(dir);
    if (fd_ < 0) return *why = "no motion device with the gamepad's phys (" + phys + ")", false;

    int clock = CLOCK_MONOTONIC;  // event times comparable with the engine's own clock
    ioctl(fd_, EVIOCSCLOCKID, &clock);
    if (pipe2(wake_, O_CLOEXEC | O_NONBLOCK) < 0) {
        *why = std::string("pipe: ") + std::strerror(errno);
        close();
        return false;
    }
    path_ = found;
    dec_.reset(res, value);
    thread_ = std::thread([this] { loop(); });
    return true;
}

void MotionDevice::close() {
    if (thread_.joinable()) {
        const char c = 1;
        (void)!write(wake_[1], &c, 1);
        thread_.join();
    }
    for (int* fd : {&fd_, &wake_[0], &wake_[1]})
        if (*fd >= 0) ::close(*fd), *fd = -1;
    path_.clear();
    std::lock_guard lock(mu_);
    queue_.clear();
}

void MotionDevice::loop() {
    input_event evs[64];
    for (;;) {
        pollfd fds[2] = {{fd_, POLLIN, 0}, {wake_[0], POLLIN, 0}};
        if (poll(fds, 2, -1) < 0) {
            if (errno == EINTR) continue;
            break;
        }
        if (fds[1].revents) return;
        if (fds[0].revents & (POLLERR | POLLHUP | POLLNVAL)) break;
        const ssize_t n = read(fd_, evs, sizeof(evs));
        if (n < 0 && (errno == EAGAIN || errno == EINTR)) continue;
        if (n <= 0) break;  // ENODEV: it went away
        for (size_t i = 0; i < size_t(n) / sizeof(input_event); i++) {
            const input_event& e = evs[i];
            MotionSample s;
            if (dec_.feed(e.type, e.code, e.value, double(e.input_event_sec) + e.input_event_usec * 1e-6, &s)) {
                std::lock_guard lock(mu_);
                if (queue_.size() >= kQueue) queue_.erase(queue_.begin());
                queue_.push_back(s);
            } else if (e.type == EV_SYN && e.code == SYN_REPORT && dec_.dropping()) {
                std::array<int, 6> value{};  // the end of what was dropped: read the state again
                if (read_axes(fd_, nullptr, &value)) dec_.resync(value);
            }
        }
    }
    failed_ = true;
}
#else
bool MotionDevice::open(const std::string&, std::string* why) {
    return *why = "motion sensors are read from Linux evdev", false;
}
void MotionDevice::close() {}
void MotionDevice::loop() {}
#endif

void MotionDevice::drain(std::vector<MotionSample>* out) {
    std::lock_guard lock(mu_);
    out->insert(out->end(), queue_.begin(), queue_.end());
    queue_.clear();
}

}  // namespace alia::platform
