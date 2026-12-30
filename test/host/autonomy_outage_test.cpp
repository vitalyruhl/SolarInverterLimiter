#include <cstdint>
#include <stdexcept>

// [MOCKED!] Use the production tick, planner, mode policy, PID and frame encoder.
// The existing fixture substitutes the received telemetry and physical I/O.
static constexpr uint32_t startUtc = 1800000000U;
static uint32_t outageUtc = startUtc;
#define main unusedLimiterCases
#include "limiter_disabled_application_test.cpp"
#undef main

namespace {
void check(bool condition, const char *description) {
    if (!condition) throw std::runtime_error(description);
}

// [MOCKED!] The second hour starts with a cheap quarter-hour. A held output
// cannot pass both the zero-demand check and the subsequent restart check.
bool peak(unsigned slot) { return slot < 16 && slot != 4; }

void publishSchedule(bool withdraw = false) {
    const unsigned first = (outageUtc - startUtc) / 900;
    for (unsigned part = 0; part < (withdraw ? 1U : 6U); ++part) {
        JsonDocument packet;
        packet["v"] = 2;
        packet["r"] = outageUtc;
        packet["t"] = startUtc + first * 900;
        packet["d"] = 900;
        packet["n"] = withdraw ? 0 : 144;
        packet["k"] = part;
        JsonArray prices = packet["p"].to<JsonArray>();
        JsonArray origins = packet["o"].to<JsonArray>();
        if (!withdraw) {
            for (unsigned i = 0; i < 24; ++i) {
                prices.add(peak(first + 24 * part + i) ? 400000 : 100000);
                origins.add(0);
            }
        }
        std::string bytes;
        serializeJson(packet, bytes);
        const char *status = futurePrices.receive(reinterpret_cast<const uint8_t *>(bytes.data()),
            unsigned(bytes.size()), outageUtc, millis(), true);
        const char *expected = withdraw ? "withdrawn" : (part == 5 ? "accepted" : "pending");
        check(!std::strcmp(status, expected), "price receiver rejected the test schedule");
    }
}

struct Feed {
    bool battery = true, victron = true, schedules = true, price = true, meters = true;
    bool alarm = false, fault = false, discharge = true, negative = false, withdraw = false;
    float soc = 85;
};

int tick(unsigned seconds, const Feed& feed) {
    clockMs = 1000ULL * (seconds + 1);
    outageUtc = startUtc + seconds;
    if (feed.withdraw) publishSchedule(true);
    else if (feed.schedules && seconds % 60 == 0) publishSchedule();
    const float price = feed.negative ? -0.01f : (peak(seconds / 900) ? 0.4f : 0.1f);
    telemetryAge.readings[control::TelemetryAge::Price] = {price, feed.price};
    telemetryAge.readings[control::TelemetryAge::Grid] = {100, feed.meters};
    telemetryAge.readings[control::TelemetryAge::Inverter] = {120, true};
    negativePriceActive = feed.negative;
    auto &source = sbtInputs.snapshot;
    source = SourceSnapshot{};
    source.batteryPermissionKnown = feed.battery || !feed.discharge;
    source.bmsWithinGrace = feed.battery || seconds < 190;
    source.sourcesWithinGrace = source.bmsWithinGrace && (feed.victron || seconds < 190);
    source.alarmRestricted = source.genuineBmsFault = feed.alarm;
    if (feed.battery) {
        source.bmsValid = source.batteryChargeStateKnown = true;
        source.batteryChargeConfirmed = source.batteryChargeAvailable = true;
        source.batteryDischargeIntentAvailable = !feed.alarm;
        source.batteryPathAvailable = feed.discharge && !feed.alarm;
        source.bmsSequence = seconds + 1;
        source.bmsSampleAgeMs = 0;
        source.soc = feed.soc;
        source.fullCapacityAh = 200;
        source.batteryVoltageV = 52;
        source.batteryW = -134;
    }
    if (feed.victron) {
        source.chargerValid = source.chargerFaultKnown = true;
        source.chargerFault = feed.fault;
        source.chargerVoltageV = 52;
        source.chargerSequence = seconds + 1;
    }
    const size_t frames = Serial2.frames.size();
    const unsigned mocks = lmg.mockSends;
    processRS485Tick();
    if (kRs485MockTransport) {
        check(Serial2.frames.empty() && lmg.mockSends == mocks + 1, "unexpected shadow I/O");
        return lastMockCommandW;
    }
    check(Serial2.frames.size() == frames + 1 && Serial2.frames.back().size() == 8,
          "expected one complete RS485 frame");
    const auto &frame = Serial2.frames.back();
    return (int(frame[4]) << 8) | frame[5];
}

void reset() {
    resetFixture(control::OperatingMode::Automatic);
    futurePrices = control::FuturePrices{};
    limiterSettings.enableController.value = true;
    dischargeBudget.connection(true);
    chargePlan.connection(true);
}

void establish(float soc = 85) {
    reset();
    int watts = 0;
    for (unsigned second = 0; second <= 10; ++second) watts = tick(second, {.soc=soc});
    check(watts > 0 && futurePlan.valid && currentDecision.economicPlanApplied, "initial plan never executed");
    check(dischargeBudget.planAvailable() && chargePlan.planAvailable(), "missing initial curves");
}

void interruption(const Feed& feed) {
    establish();
    const auto original = dischargeBudget.snapshot;
    const uint32_t originalCharge = chargePlan.snapshot.generatedAt;
    const float energyAtStart = futurePlan.availableWh;
    const auto period = planSettings.snapshot().planPublishIntervalS;
    uint32_t lastRed = 10, lastBlue = 10;
    dischargeBudget.published(true, millis());
    chargePlan.published(true, millis());
    check(original.watts[4] == 0 && original.watts[5] > 0 && original.watts[12] > 0,
          "test schedule does not exercise the intended slots");
    for (unsigned second = 11; second <= 10820; ++second) {
        const int watts = tick(second, feed);
        check(dischargeBudget.planAvailable() && chargePlan.planAvailable(), "diagnostic curve lost");
        if (dischargeBudget.publishDue(millis())) {
            dischargeBudget.published(true, millis());
            lastRed = second;
        }
        if (chargePlan.publishDue(millis())) {
            chargePlan.published(true, millis());
            lastBlue = second;
        }
        check(second - lastRed < period && second - lastBlue < period, "curve heartbeat interrupted");
        if (second < 20) continue; // Allow qualification after a source transition.
        check(futurePlan.valid, "no executable plan");
        if (!feed.battery) {
            check(futurePlan.retained && currentDecision.sourceGrace, "lost original plan during BMS gap");
            check(dischargeBudget.snapshot.generatedAt == original.generatedAt &&
                  chargePlan.snapshot.generatedAt == originalCharge, "old plan was redated");
        }
        check(peak(second / 900) ? watts > 0 : watts == 0, "output did not follow the current quarter-hour");
        check(watts <= futurePlan.batteryCeilingW, "wire output exceeds planned battery power");
    }
    if (!feed.battery) {
        // [MOCKED!] The measured AC load stays at 120 W even during the cheap slot.
        check(std::abs((energyAtStart - futurePlan.availableWh) - 360.33f) < 5,
              "outage ledger did not debit measured inverter energy");
    }
    JsonDocument state;
    check(!deserializeJson(state, buildPlanningStatePayload()) && state["economic"]["applied"].as<bool>() &&
          state["diagnosticPlansAvailable"].as<bool>(), "planning state disagrees with the live command");
    int recovered = 0;
    for (unsigned second = 10821; second <= 10880; ++second) recovered = tick(second, {});
    check(recovered > 0 && futurePlan.valid && !futurePlan.retained && currentDecision.economicPlanApplied,
          "fresh planning did not resume after recovery");
}

void stopOn(const Feed& event) {
    establish();
    Feed gap;
    gap.battery = gap.victron = false;
    for (unsigned second = 11; second < 19; ++second) tick(second, gap);
    check(tick(19, gap) > 0, "test requires a running autonomous slot before the stop");
    check(tick(20, event) == 0, "explicit stop failed to command zero");
}
} // namespace

int main() {
    RS485begin();
    unsigned failures = 0;
    auto run = [&](const char *name, auto scenario) {
        try {
            scenario();
            std::printf("PASS %s\n", name);
        } catch (const std::exception& e) {
            std::printf("FAIL %s at +%us: %s (%s, %s, %d W)\n", name, outageUtc - startUtc, e.what(),
                        futurePlan.reason, currentDecision.reason, inverterSetValue);
            ++failures;
        }
    };
    std::printf("[MOCKED!] Three-hour autonomy, profile=%s\n", kRs485MockTransport ? "planner_shadow" : "production_encoder");
    run("BMS unavailable", [] { interruption({.battery=false}); });
    run("Auto2 live selection, inputs, three-hour loss and return", [] {
        establish();
        const auto old = dischargeBudget.snapshot.generatedAt;
        auto mode = operatingModes.confirmed();
        mode.mode = control::OperatingMode::Auto2;
        operatingModes.initialize(mode);
        for (unsigned s = 11; s <= 16; ++s) tick(s, {});
        check(futurePrices.auto2Active() && futurePlan.valid && currentDecision.economicPlanApplied &&
              !std::strncmp(futurePlan.reason, "auto2_", 6), "Auto2 did not own the active controller");
        check(dischargeBudget.snapshot.generatedAt > old && chargePlan.snapshot.generatedAt ==
              dischargeBudget.snapshot.generatedAt, "Auto2 reused classic plans");
        JsonDocument hints;
        hints["v"] = 1; hints["r"] = outageUtc; hints["target"] = 75; hints["margin"] = 4;
        auto bias = hints["b"].to<JsonArray>();
        bias.add(-30000); bias.add(22000); bias.add(0);
        auto loads = hints["load"].to<JsonArray>();
        for (int i = 0; i < 96; ++i) loads.add(i == 0 ? 720 : 12000);
        const auto deliver = [&]() {
            std::string bytes;
            serializeJson(hints, bytes);
            return futurePrices.receiveAuto2(reinterpret_cast<const uint8_t*>(bytes.data()),
                                             unsigned(bytes.size()), outageUtc);
        };
        check(deliver(), "full Auto2 packet rejected");
        const auto &received = futurePrices.auto2Inputs();
        check(received.target() == 75 && received.margin() == 4 && received.load(startUtc) == 720 &&
              received.load(startUtc+86400) == 720 && received.load(startUtc+900) == 12000,
              "settings or load alignment lost");
        check(std::fabs(received.tariff(250000, 1, startUtc, startUtc+900) - .23f) < 1e-5f &&
              std::fabs(received.tariff(250000, 2, startUtc, startUtc+900) - .20f) < 1e-5f,
              "forecast correction leaked into settled prices");
        tick(17, {});
        const auto builds = futurePrices.planningBuilds();
        hints["r"] = outageUtc;
        check(deliver(), "valid heartbeat rejected");
        tick(18, {});
        check(builds == futurePrices.planningBuilds(), "heartbeat caused full rebuild");
        loads[95] = 12001; hints["target"] = 60;
        check(!deliver() && received.target() == 75, "partial invalid optional input accepted");
        const auto original = dischargeBudget.snapshot;
        check(original.valid && original.count == 144 && chargePlan.snapshot.valid, "missing Auto2 cohort");
        for (unsigned s = 19; s <= 10820; ++s) {
            const int watts = tick(s, {.battery=false, .victron=false, .schedules=false});
            check(futurePlan.retained && dischargeBudget.snapshot.generatedAt == original.generatedAt &&
                  watts <= original.watts[s / 900], "Auto2 failed held execution");
        }
        for (unsigned s = 10821; s <= 10870; ++s) tick(s, {});
        check(futurePlan.valid && !futurePlan.retained && futurePrices.auto2Active(), "Auto2 failed recovery");
        mode.mode = control::OperatingMode::Automatic;
        operatingModes.initialize(mode);
        tick(10871, {});
        check(!futurePrices.auto2Active() && futurePlan.valid && !std::strncmp(futurePlan.reason,"relative_",9),
              "failure returning to Auto");
    });
    run("Victron unavailable", [] { interruption({.victron=false}); });
    run("both unavailable", [] { interruption({.battery=false, .victron=false}); });
    run("expired price feed", [] { interruption({.schedules=false}); });
    run("missing spot price", [] { interruption({.price=false}); });
    run("both sources and both prices unavailable", [] {
        interruption({.battery=false, .victron=false, .schedules=false, .price=false});
    });
    run("no startup permission", [] {
        reset();
        check(tick(0, {.battery=false, .victron=false}) == 0 && !futurePlan.valid, "cold start used an old plan");
    });
    run("missing meter", [] { stopOn({.battery=false, .victron=false, .meters=false}); });
    run("battery alarm", [] { stopOn({.alarm=true}); });
    run("charger fault", [] { stopOn({.battery=false, .fault=true}); });
    run("known battery reserve", [] { stopOn({.soc=control::ApplicationDefaults::reserveOffSoc}); });
    run("fresh discharge denial", [] { stopOn({.discharge=false}); });
    run("known denial without BMS samples", [] { stopOn({.battery=false, .discharge=false}); });
    run("negative spot price", [] { stopOn({.battery=false, .negative=true}); });
    run("price withdrawal", [] { stopOn({.battery=false, .withdraw=true}); });
    run("depleted energy budget", [] {
        establish(control::ApplicationDefaults::reserveOnSoc);
        const Feed gap{.battery=false, .victron=false};
        check(tick(11, gap) > 0, "initial battery budget missing");
        // [MOCKED!] Measured output uses up the 5% SOC above reserve before the peak ends.
        check(tick(14200, gap) == 0 && futurePlan.retained && futurePlan.availableWh == 0,
              "autonomous output continued after measured energy was exhausted");
    });
    run("end of original plan", [] {
        establish();
        const unsigned end = dischargeBudget.snapshot.count * 900;
        check(tick(end, {.battery=false, .victron=false}) == 0 && !futurePlan.valid,
              "plan continued beyond its last slot");
    });
    return failures ? 1 : 0;
}
