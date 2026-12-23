// Rumble (runtime/rumble.hpp): what goes to the motors when. One-shots and their windows, renewals, a game calling
// rumble every frame, patterns (steps, loops, validation), the rate limit, the scale, stop, resync, replacing a long
// rumble with a shorter one. The engine only passes the time and sends the commands, so no device is needed.
#include <cmath>
#include <cstdio>
#include <optional>
#include <string>
#include <vector>

#include "runtime/rumble.hpp"

using namespace alia::runtime;

namespace {

int failures = 0;

void check(bool ok, const char* what) {
    std::printf("%s %s\n", ok ? "ok  " : "FAIL", what);
    if (!ok) failures++;
}

struct Sent {
    double t;
    Rumble::Command c;
};

// Polls every `dt` from t0 to t1 (as the engine does every frame), collecting what's sent.
std::vector<Sent> run(Rumble& r, double t0, double t1, double dt = 1.0 / 60) {
    std::vector<Sent> out;
    for (double t = t0; t < t1 - 1e-9; t += dt)
        if (auto c = r.update(t)) out.push_back({t, *c});
    return out;
}

bool covered(const std::vector<Sent>& s, double until) {  // each command lasts to the next one (and the last to `until`)
    for (size_t i = 0; i < s.size(); i++) {
        const double ends = s[i].t + s[i].c.ms / 1000.0, next = i + 1 < s.size() ? s[i + 1].t : until;
        if (s[i].c.ms > 0 && ends + 1e-6 < next) return false;
    }
    return true;
}

}  // namespace

int main() {
    {  // a one-shot longer than a window: sent once, renewed before each window ends, stopped by its own window
        Rumble r;
        r.set(0.5f, 0.25f, 2000, 10.0);
        auto c = r.update(10.0);
        check(c && c->low == 0.5f && c->high == 0.25f && c->ms == 500, "set: sent at once, a 500 ms window");
        check(!r.update(10.1), "nothing more while the window has time");
        auto s = run(r, 10.1, 13.0);
        check(s.size() == 6 && covered(s, 12.0), "renewed 150 ms before each window ends, to the end (5 renewals, then a stop)");
        check(s.back().t >= 12.0 && s.back().c.ms == 0 && s.back().c.low == 0, "... then the stop, at the end");
        check(std::abs(s[s.size() - 2].t + s[s.size() - 2].c.ms / 1000.0 - 12.0) < 0.002,
              "the last window ends with the rumble (the motors stop on time by themselves)");
        check(!r.playing(12.5) && r.level(12.5)[0] == 0, "done: not playing, level 0");
    }
    {  // a short one-shot: one command, its window the whole rumble
        Rumble r;
        r.set(1.0f, 1.0f, 200, 0.0);
        auto s = run(r, 0.0, 1.0);
        check(s.size() == 2 && s[0].c.ms == 200 && s[1].c.ms == 0 && s[1].t >= 0.2, "200 ms: one command and a stop");
    }
    {  // the game calls rumble(0.3, 0, 100) every frame: renewals, not a command a frame
        Rumble r;
        std::vector<Sent> s;
        for (int f = 0; f < 60; f++) {
            const double t = f / 60.0;
            r.set(0.3f, 0.0f, 100, t);
            if (auto c = r.update(t)) s.push_back({t, *c});
        }
        bool spaced = true;
        for (size_t i = 1; i < s.size(); i++) spaced = spaced && s[i].t - s[i - 1].t >= 2 * Rumble::kMinChange - 1e-9;
        char what[120];
        std::snprintf(what, sizeof what, "rumble every frame for 1 s: %zu commands, spaced, no gap", s.size());
        check(s.size() <= 16 && spaced && covered(s, 1.0), what);
        check(std::abs(s[0].c.low - 19.0f / 64) < 1e-6, "strengths in steps of 1/64 (0.3 -> 19/64)");
    }
    {  // a pattern: each step's strength when it starts; a loop goes on
        Rumble r;
        std::string err;
        check(r.pattern({{1, 0, 100}, {0, 1, 100}}, true, 0.0, &err), "pattern: two steps, looped");
        auto s = run(r, 0.0, 1.0, 0.001);
        bool alternate = s.size() >= 10;
        for (size_t i = 0; i + 1 < s.size(); i++)
            alternate = alternate && s[i].c.low != s[i + 1].c.low && std::abs((s[i + 1].t - s[i].t) - 0.1) < 0.002;
        check(alternate, "a change every 100 ms, left and right in turn");
        check(r.playing(100.0) && r.level(100.05)[0] == 1.0f && r.level(100.15)[1] == 1.0f, "a loop goes on");
        Rumble once;
        once.pattern({{1, 1, 60}, {0, 0, 60}, {0.5f, 0.5f, 60}}, false, 0.0, &err);
        check(once.level(0.13)[0] == 0.5f && !once.playing(0.18) && once.level(0.2)[0] == 0, "without loop it ends");
    }
    {  // validation: nothing changes on a bad pattern
        Rumble r;
        std::string err;
        r.set(0.5f, 0.5f, 1000, 0.0);
        check(!r.pattern({{1, 1, 50}}, false, 0.1, &err) && err.find("60 ms") != std::string::npos,
              "a step under 60 ms: refused, says why");
        check(!r.pattern({}, false, 0.1, &err), "no steps: refused");
        check(!r.pattern(std::vector<Rumble::Step>(257, {1, 1, 60}), false, 0.1, &err), "more than 256 steps: refused");
        check(r.level(0.2)[0] == 0.5f, "... and what was playing goes on");
    }
    {  // the rate limit: changes at most every kMinChange, the latest wins
        Rumble r;
        std::vector<Sent> s;
        for (int k = 0; k < 100; k++) {
            const double t = k * 0.005;
            r.set(float(k % 2), float((k + 1) % 2), 1000, t);
            if (auto c = r.update(t)) s.push_back({t, *c});
        }
        bool spaced = s.size() > 1;
        for (size_t i = 1; i < s.size(); i++) spaced = spaced && s[i].t - s[i - 1].t >= Rumble::kMinChange - 1e-9;
        check(spaced && s.size() <= 16, "changes every 5 ms: sent at most every 33 ms");
    }
    {  // scale, stop, resync
        Rumble r;
        r.set(1.0f, 0.5f, 5000, 0.0);
        r.update(0.0);
        r.set_scale(0.5f);
        auto c = r.update(0.1);
        check(c && c->low == 0.5f && c->high == 0.25f, "rumble_scale: on what's playing, sent at the next update");
        r.set_scale(7.0f);
        check(r.scale() == 1.0f, "scale clamped to 0..1");
        r.update(0.2);
        r.resync();
        c = r.update(0.3);
        check(c && c->low == 1.0f, "resync: sent again (the system stopped the motors while the cart was frozen)");
        r.stop();
        c = r.update(0.4);
        check(c && c->low == 0 && c->high == 0 && c->ms == 0, "stop: a stop is sent");
        check(!r.update(0.5) && !r.update(2.0), "... once");
        r.set(0.5f, 0.5f, 0, 1.0);
        check(!r.update(1.0) && !r.playing(1.0), "set with ms 0: still");
        r.set(NAN, 2.0f, 100, 2.0);
        check(r.level(2.0)[0] == 0 && r.level(2.0)[1] == 1.0f, "NaN is 0, over 1 is 1");
    }
    {  // a shorter rumble replacing a longer one of the same strength: the device is told the shorter window
        Rumble r;
        r.set(0.5f, 0.5f, 5000, 0.0);
        r.update(0.0);  // window 500 ms
        r.set(0.5f, 0.5f, 100, 0.1);
        auto c = r.update(0.1);
        check(c && c->ms == 100, "replaced by a shorter one: sent again with its window");
    }
    if (failures) std::printf("%d failed\n", failures);
    return failures ? 1 : 0;
}
