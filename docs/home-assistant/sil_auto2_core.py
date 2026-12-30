"""Local read-only observer. Only the comparison totals and price evidence survive a restart."""
import datetime as dt
import importlib.util
import json
import math
import os
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

STEP = 900
DAY = 86400
N = 144
TARIFF_CORRECTION = 0.02  # Same retail price as energy-templates.yaml.
SOURCES = {
    'schedule': 'sensor.sil_production_price_input',
    'pv': 'sensor.shed_pv_forecast_status',
    'assessment': 'sensor.sil_comparison_production_assessment',
    'config': 'sensor.sil_comparison_production_config',
    'control': 'sensor.sil_comparison_production_state',
    'charge': 'sensor.solarlimiter_charge_plan',
    'discharge': 'sensor.solarlimiter_discharge_budget',
    'load': 'sensor.total_power_usage',
    'meter': 'sensor.shed_inverter_corrected_power',
    'tariff': 'sensor.rabot_energy_current_price',
    'bms': 'sensor.sbt_bms_health',
    'charger': 'sensor.sbt_victron_health',
    'protect': 'sensor.sbt_bms_protection',
    'alarm': 'sensor.sbt_bms_alarm_bits',
    'in_ok': 'switch.sbt_bms_charge_mos_control',
    'out_ok': 'switch.sbt_bms_discharge_mos_control',
}


def module(name):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(name + '.py'))
    native = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(native)
    return native


def number(value, fallback=None):
    if isinstance(value, bool):
        return fallback
    try:
        v = float(value)
        return v if math.isfinite(v) else fallback
    except (TypeError, ValueError):
        return fallback


def snapshot(hass):
    result = {}
    for key, name in SOURCES.items():
        entity = hass.states.get(name)
        result[key] = {} if entity is None else dict(entity.attributes, status=entity.state)
    return result


def import_prices(hass, now, calibrate, premiums):
    """Bound the one-time recorder query to this sensor, one day per request."""
    from homeassistant.components.recorder.history import get_significant_states
    source = SOURCES['schedule']
    evidence = {}
    count = 0
    for ago in range(9, 0, -1):
        start = dt.datetime.fromtimestamp(now - ago * DAY, dt.timezone.utc)
        rows = get_significant_states(hass, start, start + dt.timedelta(days=1), [source],
                                      include_start_time_state=False, significant_changes_only=False)
        last = None
        for row in rows.get(source, []):
            if row.state != 'ready':
                continue
            at = int(row.last_updated.timestamp())
            attrs = dict(row.attributes)
            if at >= now or not attrs.get('tariff_aligned') or attrs.get('held'):
                continue
            # Repeated provider snapshots supply no new information in the same quarter.
            key = (at // STEP, attrs.get('t'), attrs.get('providerFetchedAt'), attrs.get('originMarket'),
                   tuple(attrs.get('o', ())), tuple(attrs.get('p', ())))
            if key != last:
                calibrate(evidence, at, attrs, premiums)
                last = key
                count += 1
    return evidence, count


def aligned(series, start, field='w', key='t'):
    first = series.get(key)
    values = series.get(field)
    if not isinstance(first, int) or first % STEP or not isinstance(values, (tuple, list)):
        return [None] * N
    offset = (start - first) // STEP
    return [number(values[j]) if 0 <= j < len(values) else None for j in range(offset, offset + N)]


def plans_match(f, slot):
    c, d, state = f['charge'], f['discharge'], f['control']
    if not all(x.get('valid') and x.get('status') == 'ready' and x.get('n') == N and
               x.get('d') == STEP and isinstance(x.get('t'), int) and x['t'] % STEP == 0 and
               x['t'] <= slot < x['t'] + N*STEP and len(x.get('w') or ()) == N for x in (c, d)):
        return False
    return (all(c.get(k) == d.get(k) for k in ('g', 't', 'pv', 'r')) and
            c.get('g') == state.get('chargeG') == state.get('dischargeG') and
            bool(state.get('diagnosticPlansAvailable')))


def clock_key(epoch, tz):
    t = dt.datetime.fromtimestamp(epoch, tz)
    return str(4*t.hour + t.minute//15)


def typical_load(store, slot, tz):
    samples = store['profile'].get(clock_key(slot, tz)) or []
    valid = [v for v in map(number, samples) if v is not None]
    return median(valid or [900])


def load_profile(store, slot, tz):
    """Map successive UTC delivery quarters to their local time-of-day history."""
    return [min(12000, max(0, round(typical_load(store, slot+i*STEP, tz)))) for i in range(96)]


def record_load(store, slot, tz, watts):
    key = clock_key(slot, tz)
    store['profile'][key] = (store['profile'].get(key, []) + [watts])[-7:]


def live_load(x, store, now, tz, load):
    """Keep real demand learning separate from the suspended comparison ledger."""
    prev = x.pop('live_load', None)
    if load is None or load < 0:
        return
    if not prev or not 0 <= now - prev['at'] <= 180:
        prev = dict(start=now, at=now, watts=load, total=0)
    slot = prev['at']//STEP*STEP
    end = min(now, slot+STEP)
    prev['total'] += (end-prev['at'])*prev['watts']
    if end == slot+STEP:
        if prev['start'] == slot:
            record_load(store, slot, tz, prev['total']/STEP)
        prev.update(start=end, total=(now-end)*prev['watts'])
    prev.update(at=now, watts=load)
    x['live_load'] = prev


def live_plan(f):
    charge, discharge = f['charge'], f['discharge']
    if (type(charge.get('g')) is not int or charge['g'] <= 0 or
            any(number(w, -1) < 0 for w in discharge['w']) or
            any(w is not None and number(w, -1) < 0 for w in charge['w'])):
        return {}
    return dict(active=True, t=charge['t'], d=STEP, n=N, g=charge['g'],
                charge=list(charge['w']), discharge=list(discharge['w']),
                auto_charge=[None]*N, auto_discharge=[None]*N)


def entry(prices, x, slot, tz, store, frame, cfg, target, margin, dispatch, now):
    """Only observations available at this instant can enter the new plan."""
    first = frame['schedule']['t']
    start = (slot - first)//STEP
    quotes = prices[start:start+N]
    if start < 0 or len(quotes) != N or any(number(p) is None for p in quotes):
        return None
    rates = [p/1e6 - TARIFF_CORRECTION for p in quotes]
    # The current household tariff remains authoritative.
    rates[0] = number(frame['tariff'].get('status'), rates[0])
    solar = aligned(frame['pv'], slot, 'forecast_w', 'forecast_start')
    solar[0] = number(frame['assessment'].get('chargerW'), solar[0])
    loads = [typical_load(store, slot+i*STEP, tz) for i in range(N)]
    loads[0] = number(frame['load'].get('status'), loads[0])
    proposal = dispatch.plan(rates, solar, loads, x['b']['wh'], x['cap'], **cfg,
                             enabled=x['b']['enabled'], first_hours=(slot+STEP-now)/3600,
                             target=target, margin=margin/100)
    return dict(t=slot, g=now, d=STEP, n=N, price=rates, load=loads, solar=solar,
                charge=[round(row['charge'], 2) for row in proposal],
                discharge=[round(row['discharge'], 2) for row in proposal],
                reasons=[row['reason'] for row in proposal],
                auto_charge=aligned(frame['charge'], slot),
                auto_discharge=aligned(frame['discharge'], slot),
                target=target, margin=margin, production_g=frame['charge']['g'],
                pv_rev=frame['pv'].get('revision'), known=sum(v is not None for v in solar))


def lots_update(lots, slot, row, price, elapsed):
    """Track free, displaced and unknown-cost Wh separately. All quantities are AC."""
    debit = row['discharge'] * elapsed
    while debit > 1e-6 and lots:
        used = min(lots[0][1], debit)
        lots[0][1] -= used
        debit -= used
        if lots[0][1] < 1e-6:
            lots.pop(0)
    for wh, cost in ((row['free'], 0.0), (row['paid'], price/.90)):
        if wh <= 1e-6:
            continue
        found = next((v for v in reversed(lots[-2:]) if v[0] == slot and v[2] == cost), None)
        if found is not None:
            found[1] += wh
        else:
            lots.append([slot, wh, cost])
    # Merge only the oldest part of a long-lived inventory and preserve its cost basis.
    if len(lots) > 1024:
        first = lots[:512]
        lots[:512] = []
        for unknown in (True, False):
            group = [v for v in first if (v[2] is None) == unknown]
            if group:
                w = sum(v[1] for v in group)
                lots.insert(0, [0, w, None if unknown else sum(v[1]*v[2] for v in group)/w])


def inventory_info(lots):
    priced = [v for v in lots if v[2] is not None]
    known = sum(v[1] for v in priced)
    basis = sum(v[1]*v[2] for v in priced)
    return dict(value_ct=round(100*basis/known, 3) if known else None,
                unstamped_wh=round(sum(v[1] for v in lots if v[2] is None), 2),
                free_wh=round(sum(v[1] for v in priced if v[2] == 0), 2))


def live_inventory(x, now, frame, price, solar, load):
    """Reconcile the controller's measured AC stock. Never mark a telemetry gap as free."""
    a, cfg = frame['assessment'], frame['config']
    available = number(a.get('availableWh'))
    lots = x.setdefault('real_lots', [])
    previous = x.pop('real_sample', None)
    if (available is None or available < 0 or not a.get('bmsValid') or
            not 0 <= now-number(a.get('received_at'), 0) <= 180):
        return {}
    delta = available - sum(v[1] for v in lots)
    slot = now//STEP*STEP
    if delta < 0:
        lots_update(lots, slot, dict(discharge=-delta, free=0, paid=0), 0, 1)
    elif delta > 0 and previous and 0 < now-previous['at'] <= 180:
        # Split an interval at the real quarter boundary. Only its earlier
        # quote is available for the elapsed portion before the boundary.
        elapsed = now-previous['at']
        before = previous['at']//STEP*STEP
        seconds = min(now, before+STEP)-previous['at']
        portion = delta*seconds/elapsed
        free = min(portion, previous['surplus']*seconds/3600)
        lots_update(lots, before, dict(discharge=0, free=free, paid=portion-free), previous['price'], 0)
        if delta > portion:
            lots.append([slot, delta-portion, None])
    elif delta > 0:
        lots.append([slot, delta, None])
    if (price is not None and load is not None and solar is not None and a.get('chargerValid')
            and cfg.get('valid') and number(cfg.get('maxOutputW'), 0) > 0):
        direct = min(cfg['maxOutputW'], max(0, load-100)) if price > 0 else 0
        x['real_sample'] = dict(at=now, price=price, surplus=max(0, solar*.9-direct)*.9)
    return inventory_info(lots)


def add(target, values):
    for k, v in values.items():
        target[k] = target.get(k, 0) + v


def integrate(x, store, now, tz, dispatch):
    """Settle elapsed time at the previous observation. Never backfill with a later plan."""
    s = x.get('sample')
    if not s or now <= s['at']:
        return
    begin = s['at']
    if now - begin > 180:
        x['gap'] = True
        x['bucket'] = {}
        x['gap_seconds'] += now - begin
        return
    while begin < now:
        slot = begin//STEP*STEP
        end = min(now, slot+STEP)
        hours = (end-begin)/3600
        bucket = x['bucket']
        if not bucket or bucket['start'] != slot:
            bucket = x['bucket'] = dict(start=slot, seconds=0, metrics={}, load=0)
        if s['simulate'] and slot == s['slot']:
            observed = s['paired']
            if not observed:
                x['gap_seconds'] += end-begin
            totals = {}
            time = dt.datetime.fromtimestamp(slot, tz)
            for k in ('a', 'b'):
                cell = x[k]
                left = cell['wh']
                r = dispatch.realize(s['price'], s['solar'], s['load'], left, x['cap'],
                                     s[k], hours=hours, enabled=cell['enabled'], **s['cfg'])
                cell.update(wh=r['available'], enabled=r['enabled'])
                if k == 'b':
                    lots_update(x['lots'], slot, r, s['price'], hours)
                value = max(0, s['load']-r['direct']-r['discharge'])*hours*s['price']/1000
                totals.update({k+'_eur': value, k+'_wh': r['discharge']*hours,
                               k+'_night': r['discharge']*hours if time.hour >= 20 or time.hour < 6 else 0,
                               k+'_free': r['free'], k+'_stock': cell['wh']-left,
                               k+'_paid': r['paid'], k+'_basis': r['paid']*s['price']/.9})
            if observed:
                totals['meter_eur'] = max(0, s['load']-s['meter'])*hours*s['price']/1000
                totals['clipped'] = int(s['clipped'])*(end-begin)
                bucket['seconds'] += end-begin
                bucket['load'] += s['load']*(end-begin)
                add(bucket['metrics'], totals)
        else:
            x['gap_seconds'] += end-begin
        if end == slot + STEP:
            if bucket['seconds'] == STEP and slot > store.get('last_settled', -1):
                daily = store['days'].setdefault(dt.datetime.fromtimestamp(slot, tz).date().isoformat(), {})
                add(daily, bucket['metrics'])
                add(daily, {'quarters': 1})
                record_load(store, slot, tz, bucket['load']/STEP)
                store['last_settled'] = slot
            else:
                x['skipped'] += 1
            x['bucket'] = {}
        begin = end

def summary(store, now, zone, price):
    local = dt.datetime.fromtimestamp(now, zone).date()
    result = {}
    for period, length in [('day', 1), ('week', 7), ('trial', 42)]:
        total = {}
        for date, data in store['days'].items():
            if 0 <= (local - dt.date.fromisoformat(date)).days < length:
                add(total, data)
        if total:
            total['delta'] = total['a_eur'] - total['b_eur']
            total['residual'] = (total['b_stock'] - total['a_stock'])*price/1000
            total['value'] = total['delta'] + total['residual']
        result[period] = {k: round(v, 5) for k, v in total.items()}
    return result


def observe(x, store, f, now, tz, dispatch, calibrate, change=None):
    """Advance the previous decision first, then make a new causal decision."""
    slot = now//STEP*STEP
    cfg, a, state = f['config'], f['assessment'], f['control']
    schedule = f['schedule']
    old = x.get('plan', {})
    prefs = store.setdefault('settings', {'target': 80, 'margin': 5})
    if change:
        key, step = change
        if key == 'target' and step in (-5, 5):
            prefs[key] = max(10, min(100, prefs[key]+step))
        elif key == 'margin' and step in (-1, 1):
            prefs[key] = max(0, min(20, prefs[key]+step))
        else:
            raise ValueError('Unknown comparison adjustment')
    premiums = tuple(number(cfg.get(key), default) for key, default in
                     [('predictionPremium12hPct', 3), ('predictionPremium24hPct', 5), ('predictionPremiumPct', 10)])
    fresh = (schedule.get('status') == 'ready' and schedule.get('tariff_aligned') is True
             and 0 <= now-number(schedule.get('lastPublishedAt'), 0) <= 180)
    adjusted, bands = calibrate(store['evidence'], now, schedule if fresh else {}, premiums)
    # A missing hourly forecast is not the same as a measured zero.
    recent = all(z.get('status') == 'ready' and 0 <= now-number(z.get('received_at'), 0) <= 180
                 for z in (a, cfg, state))
    matched = plans_match(f, slot)
    seen = lambda key: f[key].get('status')
    price, load, meter = [number(seen(k)) for k in ('tariff', 'load', 'meter')]
    solar = number(a.get('chargerW'))
    valid = (recent and matched and cfg.get('valid') and a.get('valid') and
             a.get('bmsValid') and a.get('chargerValid') and seen('bms') in ('fresh', 'ok')
             and seen('charger') in ('fresh', 'ok') and solar is not None and 0 <= solar <= 12000
             and load is not None and load >= 0 and price is not None)
    veto = (seen('protect') not in ('none', 'unknown', 'unavailable', None)
            or number(seen('alarm'), 0) != 0 or seen('in_ok') == 'off' or seen('out_ok') == 'off'
            or cfg.get('invEn') is False or state.get('manualOverride') is True
            or state.get('configuredMode') not in (None, 'automatic'))
    confirmed = (seen('protect') == 'none' and number(seen('alarm')) == 0
                 and seen('in_ok') == 'on' and seen('out_ok') == 'on')
    live = state.get('configuredMode') == 'auto2'
    live_fresh = live and state.get('status') == 'ready' and 0 <= now-number(state.get('received_at'), 0) <= 180
    if live:
        # A mode boundary invalidates the partial quarter and both virtual inventories.
        generation = max(number(state.get(k), 0) for k in ('chargeG', 'dischargeG'))
        store['resume_after'] = max(store.get('resume_after', 0), int(generation)) or now
    if 'resume_after' in store and (not live or x.get('previous_status') != 'live'):
        x.clear()
        old = {}
    if x.get('sample'):
        integrate(x, store, now, tz, dispatch)
    if not live and recent and cfg.get('valid'):
        x['cfg'] = dict(limit=cfg['maxOutputW'], offset=100, off=cfg['resOff'], on=cfg['resOn'],
                        charge_limit=1800)
    viable = (valid and confirmed and not veto and fresh and not schedule.get('held')
              and isinstance(schedule.get('t'), int) and schedule['t'] <= slot and
              schedule['t'] % STEP == 0 and schedule.get('d') == STEP and len(adjusted) >= N
              and not state.get('diagnosticPlansRetained'))
    if 'resume_after' in store:
        viable = (viable and state.get('configuredMode') == 'automatic'
                  and number(state.get('chargeG'), 0) > store['resume_after']
                  and number(a.get('fullCapacityAh'), 0) > 0 and number(a.get('availableWh'), -1) >= 0
                  and 0 <= number(a.get('soc'), -1) <= 100)
        if viable:
            del store['resume_after']
    if viable and 'cap' not in x:
        x.update(cap=number(a['fullCapacityAh'])*51.38, lots=[], bucket={}, skipped=0, gap_seconds=0, began=now)
        initial = max(0, min(number(a['availableWh']), (number(a['soc'])-cfg['resOff'])*x['cap']*.009))
        for kind in ('a', 'b'):
            x[kind] = dict(wh=initial, enabled=bool(state.get('reserveOk')))
        if initial > 0:
            x['lots'].append([slot, initial, None])
    # Never use the next tick to rewrite the preceding quarter.
    if viable and (old.get('t') != slot or change or x.get('gap') or
                   old.get('production_g') != f['charge']['g'] or
                   old.get('pv_rev') != f['pv'].get('revision') or x.get('previous_status') != 'ready'):
        target = max(prefs['target'], cfg['resOff'])
        new = entry(adjusted, x, slot, tz, store, f, x['cfg'], target, prefs['margin'], dispatch, now)
        if new:
            x.update(plan=new, gap=False)
    if live:
        live_load(x, store, now, tz, load if live_fresh else None)
        x['plan'] = live_plan(f) if live_fresh and matched else {}
    plan = x.get('plan', {})
    index = (slot-plan.get('t', 0))//STEP
    covered = 0 <= index < plan.get('n', 0)
    status = ('blocked' if veto else 'ready' if viable and covered and plan['t'] == slot
              else 'held' if covered else 'waiting')
    if live:
        status = 'live' if live_fresh else 'waiting'
    x.update(previous_status=status, sample=None)
    base = dict(updated=now, started=x.get('began'), bootstrapped=store.get('history', 0),
                bands=bands, premium=list(premiums), reason=status, auto_reason=state.get('autoReason'),
                actual_soc=a.get('soc'), real_w=meter, gap_seconds=x.get('gap_seconds', 0),
                skipped=x.get('skipped', 0), load_profile=load_profile(store, slot, tz),
                live_plan=bool(plan.get('active')), **prefs)
    if live_fresh:
        base.update(live_inventory(x, now, f, price, solar, load))
        base.update(paired=False, auto_reason=state.get('reason') or state.get('autoReason'),
                    sim_charge=plan['charge'][index] if covered else number(state.get('chargeW')),
                    sim_discharge=plan['discharge'][index] if covered else number(state.get('dischargeW')))
    elif covered and not veto:
        p = plan['price'][index] if price is None else price
        auto, sim = {}, {}
        for key in ('charge', 'discharge'):
            v = aligned(f[key], slot)[0] if matched else plan['auto_'+key][index]
            auto[key] = max(0, v or 0)
            sim[key] = plan[key][index]
        measured = bool(valid and confirmed and status == 'ready' and meter is not None
                        and state.get('economic', {}).get('applied') is True)
        x['sample'] = dict(at=now, slot=slot, paired=measured, simulate=True,
                           a=auto, b=sim, cfg=x['cfg'], load=load if load is not None else plan['load'][index],
                           solar=solar if valid else None, price=p, meter=meter, clipped=number(a.get('soc'), 0) >= 98)
        base.update(inventory_info(x['lots']))
        base.update(reason=plan['reasons'][index], paired=measured, index=index,
                    auto_charge=auto['charge'], auto_discharge=auto['discharge'],
                    sim_charge=sim['charge'], sim_discharge=sim['discharge'],
                    sim_soc=round(x['cfg']['off']+x['b']['wh']/(x['cap']*.009), 2),
                    replay_soc=round(x['cfg']['off']+x['a']['wh']/(x['cap']*.009), 2))
    elif 'cap' in x:
        x['sample'] = dict(at=now, slot=slot, simulate=False)
    rates = plan.get('price', [])[:96]
    reference = max(0, sum(rates)/len(rates)) if rates else store.get('residual_price', 0)
    store['residual_price'] = reference
    totals = summary(store, now, tz, reference)
    totals.update(last=store.get('last_settled'), residual_ct=round(100*reference, 3),
                  since=store['since'])
    return status, base, plan, totals


def tick(hass, prior, now, root, change=None):
    """Run on a worker thread. Never publish from this module."""
    dispatch = module('sil_auto2_dispatch')
    prices = module('sil_auto2_prices')
    calibrate = prices.calibrate
    f = snapshot(hass)
    tz = ZoneInfo(hass.config.time_zone)
    runtime = json.loads(prior) if prior else {}
    path = Path(root) / 'comparison.json'
    if 'store' not in runtime:
        if path.is_file():
            runtime['store'] = json.loads(path.read_text(encoding='utf-8'))
        else:
            runtime['store'] = dict(since=now, evidence={}, days={}, profile={})
        if 'history' not in runtime['store'] or 'last_days' not in runtime['store']['evidence']:
            try:
                evidence, count = import_prices(hass, now, calibrate, (3, 5, 10))
            except Exception:
                evidence, count = {}, -1
            if count > 0 or not runtime['store']['evidence']:
                runtime['store'].update(evidence=evidence, history=count)
    store = runtime['store']
    x = runtime.setdefault('session', {})
    before = x.get('plan', {})
    fence = store.get('resume_after')
    status, info, plan, totals = observe(x, store, f, now, tz, dispatch, calibrate, change)
    info['latest'] = prices.last_stats(store['evidence'])
    if runtime.get('saved') != now//STEP or change or fence != store.get('resume_after'):
        keep = (dt.datetime.fromtimestamp(now, tz).date()-dt.timedelta(days=41)).isoformat()
        store['days'] = {k:v for k,v in store['days'].items() if k >= keep}
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix('.next')
        tmp.write_text(json.dumps(store, allow_nan=False, separators=(',', ':')), encoding='utf-8')
        os.replace(tmp, path)
        runtime['saved'] = now//STEP
    publish = plan and (before.get('g') != plan.get('g') or before.get('active') != plan.get('active')
                        or (change and not plan.get('active')))
    return (json.dumps(runtime, allow_nan=False, separators=(',', ':')), status, info,
            plan if publish else None, totals)
