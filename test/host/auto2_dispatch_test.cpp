// [MOCKED!] Synthetic sensor readings. No ESP, broker or serial connection.
#include <cassert>
#include <cmath>
#include <cstring>
#include <iomanip>
#include <iostream>

// Compile with the function-style macros often present in Arduino builds.
#define min(a,b) invalid_min_macro
#define max(a,b) invalid_max_macro
#include "control/Auto2Dispatch.h"
#undef max
#undef min

using namespace control;

static_assert(sizeof(Auto2Dispatch) <= 4096, "Keep Auto2 scratch below 4 KiB");
static Auto2Dispatch planner;
static Auto2Input slots[144];
static Auto2Output rows[144];
static unsigned reads, writes;

static bool run(unsigned count, const Auto2Config &cfg) {
    reads = writes = 0;
    return planner.plan(count, cfg, [](unsigned i) {
        assert(i < 144);
        ++reads;
        return slots[i];
    }, [](unsigned i, const Auto2Output &row) {
        assert(i == writes && i < 144);
        assert(row.chargeW >= 0 && row.dischargeW >= 0 && row.availableWh >= 0);
        assert(row.chargeW * row.dischargeW == 0);
        rows[writes++] = row;
    });
}

static void checkCases() {
    Auto2Config cfg{0, 1000, 80, 0.05f, 900, 100, 5, 8, 1800, true};
    slots[0] = {0.18f, 500, 550, 0.25f};
    slots[1] = {0.25f, -1, 550, 0.25f};
    assert(run(2, cfg) && reads == 4 && writes == 2);
    assert(rows[0].chargeW == 0 && rows[1].dischargeW == 0);
    slots[1].price = 0.26f;
    assert(run(2, cfg));
    assert(std::fabs(rows[0].chargeW - 450) < 0.001f && !std::strcmp(rows[0].reason, "shift"));
    assert(std::fabs(rows[1].dischargeW - 405) < 0.001f && rows[1].availableWh == 0);
    slots[0] = {-0.01f, 500, 750, 0.1f};
    assert(run(1, cfg) && !std::strcmp(rows[0].reason, "price_stop"));
    assert(std::fabs(rows[0].availableWh - 40.5f) < 0.001f);
    cfg.availableWh = 810;
    slots[0] = {0.3f, 1800, 100, 0.25f};
    assert(run(1, cfg) && std::fabs(rows[0].availableWh - 855) < 0.001f);
    assert(!run(0, cfg) && reads == 0 && writes == 0);
    assert(!run(145, cfg) && reads == 0 && writes == 0);
    slots[0].hours = 0;
    assert(!run(2, cfg) && writes == 0);
    slots[0].hours = 0.25f;
    slots[1].price = NAN;
    assert(!run(2, cfg) && writes == 0);
    cfg.on = cfg.off;
    assert(!run(1, cfg) && reads == 0 && writes == 0);
}

int main(int argc, char **argv) {
    checkCases();
    if (argc == 1) {
        std::cout << "[MOCKED!] Auto2 checks passed. Scratch bytes: " << sizeof(planner) << '\n';
        return 0;
    }
    if (argc != 2 || std::strcmp(argv[1], "--parity")) return 2;
    std::cout << std::setprecision(9);
    unsigned n;
    Auto2Config c{};
    while (std::cin >> n) {
        if (n > 144 || !(std::cin >> c.availableWh >> c.capacityWh >> c.target >> c.margin
                >> c.limitW >> c.offsetW >> c.off >> c.on >> c.chargeLimitW >> c.enabled)) return 3;
        for (unsigned i = 0; i < n; ++i) {
            Auto2Input &s = slots[i];
            if (!(std::cin >> s.price >> s.solarW >> s.loadW >> s.hours)) return 4;
        }
        if (!run(n, c) || writes != n) return 5;
        for (unsigned i = 0; i < n; ++i) {
            const Auto2Output &r = rows[i];
            std::cout << r.chargeW << ' ' << r.dischargeW << ' ' << r.availableWh << ' ' << r.reason << '\n';
        }
    }
    return std::cin.eof() ? 0 : 6;
}
