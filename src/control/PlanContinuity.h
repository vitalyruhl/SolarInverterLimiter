#pragma once
#include "FuturePrices.h"
#include "CurrentControl.h"

namespace control {
// A diagnostic MQTT frame never authorizes output. Only a complete local
// projection can be used, with its original slot boundaries and energy ledger.
class PlanContinuity {
    uint32_t previousMs_ = 0;
    bool started_ = false, dischargeConfirmed_ = false;
public:
    static bool relativePricePositive(const FuturePrices &prices, uint32_t utc, bool fresh, float current) {
        float price = 0;
        return prices.priceAt(utc, 1, price) && price > 0 && (!fresh || current > 0);
    }
    void update(FuturePrices &prices, FuturePlan &plan, CurrentInputs &in,
                uint32_t utc, uint32_t nowMs, int maximumW, float inverterW,
                bool batteryPathAvailable) {
        float raw = 0;
        const bool covered = prices.priceAt(utc, 1, raw);
        if (!in.priceValid && covered) {
            in.price = raw;
            in.priceValid = true;
        }
        in.relativePricePositive = relativePricePositive(prices, utc, in.priceValid, in.price);
        in.autonomousSlot = false;
#if SIL_RELATIVE_TIME_POLICY
        const uint32_t elapsed = started_ ? uint32_t(nowMs - previousMs_) : 0;
        started_ = true;
        previousMs_ = nowMs;
        if (in.batteryPermissionKnown)
            dischargeConfirmed_ = batteryPathAvailable && in.batteryDischargeIntentAvailable;
        if (in.knownSourceFault || (in.alarmRestricted && !in.softwareMosLockOnly) || in.chargerFault)
            dischargeConfirmed_ = false;

        // The normal planner integrates signed DC power only with a valid BMS.
        // Debit measured AC output while blind, never credit forecast charging.
        if (!prices.energyTickReady_ && prices.energyKnown_ && elapsed) {
            const float spent = in.metersValid && std::isfinite(inverterW)
                ? std::max(0.0f, inverterW) : float(std::max(0, maximumW));
            prices.energyWh_ = std::max(0.0f, prices.energyWh_ -
                spent * float(elapsed) / (3600000.0f * kDischargeEfficiency));
        }
        const auto &budget = prices.economicBudget_;
        const bool timed = utc >= budget.start && utc >= budget.generatedAt &&
            uint64_t(utc) < uint64_t(budget.start) + 900ULL * budget.count;
        if (!plan.valid && budget.valid && prices.economicQualified_ && timed &&
            covered && prices.energyKnown_ && maximumW > 0 && !in.knownSourceFault &&
            !in.chargerFault && (!in.alarmRestricted || in.softwareMosLockOnly)) {
            const unsigned slot = (utc - budget.start) / 900UL;
            const float hoursLeft = float(900 - (utc - budget.start) % 900) / 3600.0f;
            const float solar = in.chargerValid && std::isfinite(in.chargerW)
                ? std::max(0.0f, in.chargerW) : 0.0f;
            plan.availableWh = prices.energyWh_ * kDischargeEfficiency;
            plan.chargeTargetW = std::min(prices.projectedChargeW_[slot],
                solar * float(kRelativeChargeEfficiency));
            const float usableSolar = std::max(0.0f, solar -
                plan.chargeTargetW / float(kRelativeChargeEfficiency));
            plan.directPvCeilingW = int(std::min(float(maximumW), usableSolar * kDischargeEfficiency));
            plan.batteryCeilingW = dischargeConfirmed_ ? int(std::min({
                float(budget.watts[slot]), plan.availableWh / hoursLeft,
                float(maximumW - plan.directPvCeilingW)})) : 0;
            plan.valid = plan.retained = true;
            plan.relativePricePositive = in.relativePricePositive;
            plan.reason = !in.bmsValid ? "retained_bms" : "retained_plan";
            prices.liveTierIndex_ = slot;
            prices.economicValid_ = prices.degraded_ = true;
            in.autonomousSlot = true;
        }
#endif
        in.futureValid = plan.valid;
        in.futurePvCeilingW = plan.directPvCeilingW;
        in.futurePriceTier = prices.currentPriceTier();
        in.futureBatteryCeilingW = in.batteryPermissionKnown && !batteryPathAvailable ? 0 : plan.batteryCeilingW;
        in.futureChargeTargetW = plan.chargeTargetW;
        in.futureReason = plan.reason;
    }
};
} // namespace control
