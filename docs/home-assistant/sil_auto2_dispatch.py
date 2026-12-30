"""Auto2 quarter-hour planning and fixed-intent replay, without external state.

Prices are adjusted EUR/kWh. Energy inside the planner is deliverable AC Wh
above reserve. A DC Wh of PV can supply 0.9 AC Wh now or 0.81 AC Wh later.
"""

from collections import namedtuple
from math import isfinite


_IN = 0.9
_OUT = 0.9
_EPS = 1e-8
_Slot = namedtuple("_Slot", "price hours solar_known direct residual surplus flexible")


def _check(*values):
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not isfinite(v) for v in values):
        raise ValueError("Expected finite numeric inputs")


def _bounds(available, capacity, off, on, limit, offset, charge_limit):
    _check(available, capacity, off, on, limit, offset, charge_limit)
    if capacity <= 0 or not 0 <= off < on <= 100 or min(limit, offset, charge_limit) < 0:
        raise ValueError("Invalid capacity, reserve or power limits")
    maximum = capacity * _OUT * (100 - off) / 100
    restart = capacity * _OUT * (on - off) / 100
    return min(maximum, max(0.0, available)), maximum, restart


def _slot(price, solar, load, hours, limit, offset, charge_limit):
    _check(price, load, hours)
    if not 0 < hours <= 0.25:
        raise ValueError("Expected a positive duration of at most 15 minutes")
    if solar is not None:
        _check(solar)
    pv = max(0.0, solar or 0.0) * _OUT * hours
    demand = min(limit, max(0.0, load - offset)) * hours if price > 0 else 0.0
    direct = min(demand, pv)
    # Charge limit applies at the battery terminals, after charging losses.
    room = charge_limit * _OUT * hours
    surplus = min(room, (pv - direct) * _IN)
    flexible = min(room - surplus, direct * _IN)
    return _Slot(price, hours, solar is not None, direct, demand - direct, surplus, flexible)


def _latch(stock, restart, enabled):
    if stock <= _EPS:
        return False
    return stock + _EPS >= restart or bool(enabled)


def _allocate(slot, stock, maximum, restart, enabled, want_charge, want_discharge):
    """Apply the requested AC Wh to actual PV, household demand and headroom."""
    enabled = _latch(stock, restart, enabled)
    free = min(maximum - stock, slot.surplus)
    paid = max(0.0, min(slot.flexible, maximum - stock - free, want_charge - free))
    stored = free + paid
    direct = max(0.0, slot.direct - paid / _IN)
    output = min(want_discharge, stock, slot.residual) if enabled and stored == 0 else 0.0
    end = min(maximum, max(0.0, stock + stored - output))
    if slot.price <= 0:
        reason = "price_stop"
    elif paid > _EPS:
        reason = "shift"
    elif free > _EPS:
        reason = "surplus"
    elif output > _EPS:
        reason = "discharge"
    elif slot.residual > _EPS:
        reason = "hold" if enabled else "reserve"
    else:
        reason = "direct" if direct > _EPS else "hold"
    return {
        "charge": stored / (_OUT * slot.hours),
        "discharge": output / slot.hours,
        "direct": direct / slot.hours,
        "available": end,
        "free": free,
        "paid": paid,
        "reason": reason,
        "enabled": _latch(end, restart, enabled),
        "solar_known": slot.solar_known,
    }


def realize(price, solar, load, available, capacity, intent, *, hours=0.25,
            limit=900, offset=100, off=5, on=8, enabled=True, charge_limit=1800):
    """Replay fixed W intents against observed conditions, including any surplus.

    Charge is DC W into the battery. Discharge and direct use are AC W.
    Free and paid are deliverable AC Wh gained during this interval.
    """
    stock, maximum, restart = _bounds(available, capacity, off, on, limit, offset, charge_limit)
    slot = _slot(price, solar, load, hours, limit, offset, charge_limit)
    charge, discharge = intent["charge"], intent["discharge"]
    _check(charge, discharge)
    if min(charge, discharge) < 0:
        raise ValueError("Charge and discharge intents must be nonnegative")
    return _allocate(slot, stock, maximum, restart, enabled, charge * _OUT * hours, discharge * hours)


def _offer(curve, cost, amount):
    """Replace the most valuable future uses that this PV can supply more cheaply."""
    filled = 0.0
    while amount > _EPS and curve and curve[0][0] > cost + _EPS:
        taken = min(curve[0][1], amount)
        amount -= taken
        filled += taken
        curve[0][1] -= taken
        if curve[0][1] <= _EPS:
            curve.pop(0)
    if filled > _EPS:
        curve.append([cost, filled])
        curve.sort(reverse=True)


def _future_values(slots, maximum, margin):
    # Descending price bands contain the marginal value of each AC Wh held
    # before the next slot. Their total width is the usable battery capacity.
    curve = [[0.0, maximum]]
    values = [None] * len(slots)
    for i in range(len(slots) - 1, -1, -1):
        slot = slots[i]
        cost = slot.price / _IN + margin
        protected = sum(wh for value, wh in curve if value > slot.price + _EPS)
        profitable = sum(wh for value, wh in curve if value > cost + _EPS)
        values[i] = protected, profitable
        # Demand competes for existing stock. Trim the least valuable uses
        # so the same Wh is never assigned to multiple future quarters.
        remaining = slot.residual
        if remaining > _EPS:
            curve.append([slot.price, remaining])
            curve.sort(reverse=True)
            while remaining > _EPS:
                taken = min(remaining, curve[-1][1])
                remaining -= taken
                curve[-1][1] -= taken
                if curve[-1][1] <= _EPS:
                    curve.pop()
        _offer(curve, 0.0, slot.surplus)
        _offer(curve, cost, slot.flexible)
    return values


def plan(prices, solar, loads, available, capacity, *, target=80, margin=0.05, limit=900,
         offset=100, off=5, on=8, enabled=True, first_hours=0.25, charge_limit=1800):
    """Plan up to 144 quarters from current AC stock and full DC capacity in Wh.

    Only the first slot can be partial. Unknown PV earns no recharge credit.
    The target limits discretionary storage, while surplus may fill to 100%.
    Returns the same fields as realize() for each quarter.
    """
    if not 1 <= len(prices) <= 144 or len(prices) != len(solar) or len(prices) != len(loads):
        raise ValueError("Expected 1 to 144 aligned price, PV and load slots")
    stock, maximum, restart = _bounds(available, capacity, off, on, limit, offset, charge_limit)
    _check(target, margin)
    if not off <= target <= 100 or margin < 0:
        raise ValueError("Invalid storage target or margin")
    target_wh = capacity * _OUT * (target - off) / 100
    slots = [_slot(p, s, w, first_hours if i == 0 else 0.25, limit, offset, charge_limit)
             for i, (p, s, w) in enumerate(zip(prices, solar, loads))]
    result = []
    for slot, (protected, profitable) in zip(slots, _future_values(slots, maximum, margin)):
        want_charge = max(0.0, min(target_wh, profitable) - stock)
        want_discharge = max(0.0, stock - protected)
        row = _allocate(slot, stock, maximum, restart, enabled, want_charge, want_discharge)
        stock, enabled = row["available"], row["enabled"]
        result.append(row)
    return result
