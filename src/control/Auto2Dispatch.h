#pragma once

#include <cmath>

namespace control {

// Adjusted EUR/kWh, PV DC watts (negative means unknown), household AC watts.
struct Auto2Input { float price, solarW, loadW, hours; };
struct Auto2Output { float chargeW, dischargeW, availableWh; const char *reason; };
struct Auto2Config {
    float availableWh, capacityWh, target, margin, limitW, offsetW, off, on, chargeLimitW;
    bool enabled;
};

// Rebuild only. Keep this workspace out of the control task stack.
// The curve is sorted by marginal value, with its most valuable use at the end.
// Widths and inventory are deliverable AC Wh above reserve. Capacity is DC Wh.
class Auto2Dispatch {
    static constexpr unsigned slots = 144;
    static constexpr float efficiency = 0.9f;
    // Ignore sub-milliwatt-hour residue from subtracting float band widths.
    // Price comparisons allow round-off at the acquisition margin.
    static constexpr float epsilon = 0.0005f;
    static constexpr float priceEpsilon = 1e-7f;
    struct Band { float price, wh; };
    struct Value { float protectedWh, profitableWh; };
    struct Slot { float direct, residual, surplus, flexible; };
    // Residual demand and unavoidable PV surplus are mutually exclusive.
    // Each slot can add one of those bands and one flexible-storage band.
    Band curve_[2 * slots + 1];
    Value values_[slots];
    unsigned size_;

    static float smaller(float a, float b) { return a < b ? a : b; }
    static float positive(float a) { return a > 0 ? a : 0; }
    static bool valid(const Auto2Config &c) {
        return (std::isfinite)(c.availableWh) && (std::isfinite)(c.capacityWh) && c.capacityWh > 0 &&
            (std::isfinite)(c.target) && c.target >= c.off && c.target <= 100 &&
            (std::isfinite)(c.margin) && c.margin >= 0 &&
            (std::isfinite)(c.limitW) && c.limitW >= 0 &&
            (std::isfinite)(c.offsetW) && c.offsetW >= 0 &&
            c.off >= 0 && c.off < c.on && c.on <= 100 &&
            (std::isfinite)(c.chargeLimitW) && c.chargeLimitW >= 0;
    }

    static Slot slot(const Auto2Input &s, const Auto2Config &c) {
        const float pv = positive(s.solarW) * efficiency * s.hours;
        const float demand = s.price > 0 ? smaller(c.limitW, positive(s.loadW - c.offsetW)) * s.hours : 0;
        const float direct = smaller(demand, pv);
        const float room = c.chargeLimitW * efficiency * s.hours;
        const float surplus = smaller(room, (pv - direct) * efficiency);
        return {direct, demand - direct, surplus, smaller(room - surplus, direct * efficiency)};
    }

    void insert(float price, float wh) {
        if (wh <= epsilon) return;
        unsigned i = size_;
        while (i && curve_[i - 1].price > price) {
            curve_[i] = curve_[i - 1];
            --i;
        }
        curve_[i] = {price, wh};
        ++size_;
    }

    // Reserving demand displaces the least valuable uses beyond capacity.
    void demand(float price, float wh) {
        if (wh <= epsilon) return;
        insert(price, wh);
        unsigned start = 0;
        while (wh > epsilon && start < size_) {
            const float taken = smaller(wh, curve_[start].wh);
            wh -= taken;
            curve_[start].wh -= taken;
            if (curve_[start].wh <= epsilon) ++start;
        }
        if (start) {
            size_ -= start;
            for (unsigned i = 0; i < size_; ++i) curve_[i] = curve_[start + i];
        }
    }

    // Future PV supplies the highest-value demand it can satisfy more cheaply.
    void offer(float cost, float wh) {
        float filled = 0;
        while (wh > epsilon && size_ && curve_[size_ - 1].price > cost + priceEpsilon) {
            Band &band = curve_[size_ - 1];
            const float taken = smaller(wh, band.wh);
            band.wh -= taken;
            wh -= taken;
            filled += taken;
            if (band.wh <= epsilon) --size_;
        }
        insert(cost, filled);
    }

    static bool latched(float stock, float restart, bool enabled) {
        return stock > epsilon && (enabled || stock + epsilon >= restart);
    }

public:
    // Read must return stable data during both passes. Validate every slot
    // before publishing any result. Write receives rows in chronological order.
    template<class Read, class Write>
    bool plan(unsigned count, const Auto2Config &cfg, Read read, Write write) {
        if (!count || count > slots || !valid(cfg)) return false;
        const float perPercent = cfg.capacityWh * efficiency / 100;
        const float maximum = perPercent * (100 - cfg.off);
        const float restart = perPercent * (cfg.on - cfg.off);
        const float target = perPercent * (cfg.target - cfg.off);
        size_ = 1;
        curve_[0] = {0, maximum};
        for (unsigned i = count; i-- > 0;) {
            const Auto2Input s = read(i);
            if (!(std::isfinite)(s.price) || !(std::isfinite)(s.solarW) || !(std::isfinite)(s.loadW) ||
                !(s.hours > 0 && s.hours <= 0.25f) || (i && s.hours != 0.25f)) return false;
            const float cost = s.price / efficiency + cfg.margin;
            if (!(std::isfinite)(cost)) return false;
            Value &value = values_[i];
            value = {0, 0};
            for (unsigned j = size_; j-- > 0;) {
                const Band &band = curve_[j];
                if (band.price > s.price + priceEpsilon) value.protectedWh += band.wh;
                if (band.price > cost + priceEpsilon) value.profitableWh += band.wh;
            }
            const Slot q = slot(s, cfg);
            demand(s.price, q.residual);
            offer(0, q.surplus);
            offer(cost, q.flexible);
        }
        float stock = smaller(maximum, positive(cfg.availableWh));
        bool enabled = latched(stock, restart, cfg.enabled);
        for (unsigned i = 0; i < count; ++i) {
            const Auto2Input s = read(i);
            const Slot q = slot(s, cfg);
            const float freeWh = smaller(maximum - stock, q.surplus);
            const float room = smaller(target, values_[i].profitableWh) - stock - freeWh;
            const float paidWh = smaller(q.flexible, positive(room));
            const float stored = freeWh + paidWh;
            const float output = enabled && stored == 0 ?
                smaller(q.residual, positive(stock - values_[i].protectedWh)) : 0;
            stock = smaller(maximum, positive(stock + stored - output));
            const char *reason = s.price <= 0 ? "price_stop" :
                paidWh > epsilon ? "shift" : freeWh > epsilon ? "surplus" :
                output > epsilon ? "discharge" : q.residual > epsilon ? (enabled ? "hold" : "reserve") :
                q.direct > epsilon ? "direct" : "hold";
            const Auto2Output row{stored / (efficiency * s.hours), output / s.hours, stock, reason};
            write(i, row);
            enabled = latched(stock, restart, enabled);
        }
        return true;
    }
};

} // namespace control
