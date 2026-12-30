#pragma once
#include "JsonArena.h"
#include <cstdint>
#include <cstring>

namespace control {
// Optional observations, never commands. A lost feed cannot withdraw a plan.
// Use the latest complete local day profile cyclically beyond its first day.
class Auto2Inputs {
    uint32_t revision_ = 0;
    uint16_t load_[96] = {};
    int32_t bias_[3] = {};
    unsigned target_ = 80, margin_ = 5;
    bool changed_ = false;
public:
    bool changed() const { return changed_; }
    void applied() { changed_ = false; }
    uint32_t revision() const { return revision_; }
    unsigned target() const { return target_; }
    unsigned margin() const { return margin_; }
    float load(uint32_t slot) const {
        return revision_ ? float(load_[(slot / 900 + 96 - revision_ / 900 % 96) % 96]) : 900.0f;
    }
    int32_t bias(unsigned band) const { return band < 3 ? bias_[band] : 0; }
    float tariff(int32_t micro, unsigned origin, uint32_t utc, uint32_t slot) const {
        const uint32_t lead = slot > utc ? slot - utc : 0;
        const int32_t correction = origin == 2 && lead && lead <= 36 * 3600UL
            ? bias_[lead <= 12 * 3600UL ? 0 : lead <= 24 * 3600UL ? 1 : 2] : 0;
        return float(micro + correction - 20000) * .000001f;
    }
    bool receive(JsonArena &arena, const uint8_t *bytes, unsigned length, uint32_t now) {
        if (!bytes || !length || length > 768 || std::memchr(bytes, 0, length) || now < 1704067200UL) return false;
        arena.reset();
        JsonDocument doc(&arena);
        if (deserializeJson(doc, bytes, length) || !doc["v"].is<unsigned>() || doc["v"].as<unsigned>() != 1 ||
            !doc["r"].is<uint32_t>() || !doc["target"].is<unsigned>() || !doc["margin"].is<unsigned>()) return false;
        const uint32_t r = doc["r"].as<uint32_t>();
        const unsigned target = doc["target"].as<unsigned>(), margin = doc["margin"].as<unsigned>();
        const auto bias = doc["b"].as<JsonArrayConst>(), load = doc["load"].as<JsonArrayConst>();
        if (r < revision_ || uint64_t(r) > uint64_t(now) + 10 || uint64_t(r) + 180 < now ||
            target < 10 || target > 100 || margin > 20 || bias.size() != 3 || load.size() != 96) return false;
        for (JsonVariantConst value : bias)
            if (!value.is<int32_t>() || value.as<int32_t>() < -30000 || value.as<int32_t>() > 30000) return false;
        for (JsonVariantConst value : load)
            if (!value.is<unsigned>() || value.as<unsigned>() > 12000) return false;
        // An identical heartbeat is not a reason to run the solver again.
        changed_ |= !revision_ || target_ != target || margin_ != margin || r / 900 != revision_ / 900;
        unsigned i = 0;
        for (JsonVariantConst value : bias) {
            changed_ |= bias_[i] != value.as<int32_t>();
            bias_[i++] = value.as<int32_t>();
        }
        i = 0;
        for (JsonVariantConst value : load) {
            changed_ |= load_[i] != value.as<unsigned>();
            load_[i++] = uint16_t(value.as<unsigned>());
        }
        target_ = target;
        margin_ = margin;
        revision_ = r;
        return true;
    }
};
} // namespace control
