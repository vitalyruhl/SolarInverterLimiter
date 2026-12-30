"""Causal calibration of SIL forecast slots. All persisted prices are micro-EUR/kWh."""
from statistics import median

DAY = 86400
CENT = 10000


def _last_quote(memory, now, prices, origins, start):
    """Separately compare the latest published forecast before first confirmation."""
    by_day = memory.setdefault('last_days', {})
    pending = memory.setdefault('last_pending', {})
    for key in list(by_day):
        if int(key) < now // DAY - 21:
            del by_day[key]
    for key in list(pending):
        if int(key) + 900 <= now:
            del pending[key]
    for i, origin in enumerate(origins):
        target = start + i * 900
        key = str(target)
        if not now - 900 < target <= now + 36 * 3600 or pending.get(key) == []:
            continue
        if origin == 2 and target > now:
            pending[key] = [prices[i], now]
        elif origin == 1:
            if key in pending:
                previous, published = pending[key]
                if 0 < now - published <= 3600:
                    error = prices[i] - previous
                    row = by_day.setdefault(str(target // DAY), [0, 0, 0, 0, 0])
                    row[0] += 1
                    row[1] += error > 0
                    row[2] += error < 0
                    row[3] += error
                    row[4] += abs(error)
            pending[key] = []


def last_stats(memory):
    rows = memory.get('last_days', {}).values()
    n, up, down, total, absolute = [sum(r[i] for r in rows) for i in range(5)]
    return dict(n=n, up=up, down=down, days=len(rows),
                bias=total / CENT / n if n else None, mae=absolute / CENT / n if n else None)


def _settle(days, target, final, forecasts):
    # One row per UTC delivery day and band. Retain the exact signed errors and
    # only sums for the old policy, prospective model, trial count and trial gain.
    rows = days.setdefault(str(target // DAY), [[[], 0, 0, 0, 0] for _ in range(3)])
    for row, point in zip(rows, forecasts):
        if point is None:
            continue
        raw, old, trial = point
        error = final - raw
        row[0].append(error)
        row[1] += abs(error - old)
        row[2] += abs(error - (trial or 0))
        if trial is not None:
            row[3] += 1
            row[4] += abs(error) - abs(error - trial)


def _estimate(rows):
    errors = [value for row in rows for value in row[0]]
    n = len(errors)
    if not n:
        return None, dict(n=0, days=0, bias=None, mae=None, old_mae=None, model_mae=None, offset=0.0)
    # Daily medians give clustered quarters from one delivery date one vote.
    daily = [median(row[0]) for row in rows if len(row[0]) >= 4]
    trial = None
    if len(daily) >= 5 and n >= 32:
        shrunk = round(median(daily) * len(daily) / (len(daily) + 4))
        trial = min(3 * CENT, max(-3 * CENT, shrunk))
    gains = [row[4] for row in rows if row[3] >= 4]
    tested = sum(row[3] for row in rows)
    raw = sum(map(abs, errors))
    model = sum(row[2] for row in rows)
    use = (trial is not None and tested >= 16 and len(gains) >= 3 and model < raw
           and sum(g > 0 for g in gains) * 2 > len(gains))
    scale = CENT * n
    return trial, dict(n=n, days=len(rows), bias=sum(errors) / scale, mae=raw / scale,
                       old_mae=sum(row[1] for row in rows) / scale,
                       model_mae=model / scale if tested else None, offset=trial / CENT if use else 0.0)


def calibrate(memory, now, schedule, premiums=(3, 5, 10)):
    """Return adjusted micro-EUR/kWh and three bands of ct/kWh statistics.

    Pass a dedicated JSON dictionary and Unix seconds. Bias is market minus raw.
    MAEs cover identical pairs, using raw during model warmup. No Rabot adjustment.
    """
    schedule = schedule or {}
    prices = list(schedule.get("p") or [])
    origins = schedule.get("o") or []
    start, revision = schedule.get("t"), schedule.get("r")
    previous = memory.get("seen", -1)
    valid = (type(start) is int and start % 900 == 0 and schedule.get("d") == 900
             and 0 < len(prices) == len(origins) == schedule.get("n") <= 288
             and all(type(p) is int and -2000000 <= p <= 10000000 for p in prices)
             and all(type(o) is int and o in (0, 1, 2) for o in origins)
             and schedule.get("tariff_aligned") is True
             and type(revision) is int and 0 <= revision <= now and now >= previous)
    learn = (valid and revision > previous and schedule.get("held") is False
             and len(premiums) == 3 and all(type(p) in (float, int) and 0 <= p <= 100 for p in premiums))
    # Keep three complete prior weeks and any already published future markets.
    days = {key: rows for key, rows in memory.get("days", {}).items()
            if now >= previous and int(key) >= now // DAY - 21}
    pending = {key: row for key, row in memory.get("pending", {}).items() if int(key) + 900 > now}
    if learn:
        _last_quote(memory, now, prices, origins, start)
        for i, origin in enumerate(origins):
            target = start + i * 900
            if origin == 1 and now - 900 < target <= now + 72 * 3600:
                key = str(target)
                if pending.get(key):
                    _settle(days, target, prices[i], pending[key])
                # Remember even a market seen before any forecast. Never reopen it.
                pending[key] = []
        memory.update(seen=now, days=days, pending=pending)
    estimates = [_estimate([rows[b] for rows in days.values() if rows[b][0]]) for b in range(3)]
    stats = [result for _, result in estimates]
    if valid:
        for i, origin in enumerate(origins):
            target = start + i * 900
            lead = target - now
            if origin != 2 or not 0 < lead <= 36 * 3600:
                continue
            key = str(target)
            if pending.get(key) == []:
                continue
            band = (lead - 1) // (12 * 3600)
            if learn:
                row = pending.setdefault(key, [None] * 3)
                if row[band] is None:
                    old = round(abs(prices[i]) * premiums[band] / 100)
                    row[band] = [prices[i], old, estimates[band][0]]
            prices[i] += round(stats[band]["offset"] * CENT)
    return prices, stats
