"""Publish optional Auto2 planning inputs whenever the observer updates its timestamp."""
import datetime
import json


def _auto2_inputs(attrs, now):
    revision = attrs.get('updated')
    target = attrs.get('target')
    margin = attrs.get('margin')
    loads = attrs.get('load_profile')
    bands = attrs.get('bands')
    if (type(revision) is not int or not 0 <= now-revision <= 180
            or type(target) is not int or not 10 <= target <= 100
            or type(margin) is not int or not 0 <= margin <= 20
            or not isinstance(loads, (list, tuple)) or len(loads) != 96
            or not isinstance(bands, (list, tuple)) or len(bands) != 3):
        return None
    for watts in loads:
        if type(watts) is not int or not 0 <= watts <= 12000:
            return None
    offsets = []
    for band in bands:
        offset = band.get('offset') if isinstance(band, dict) else None
        if type(offset) not in (int, float) or not -3 <= offset <= 3:
            return None
        offsets.append(round(offset*10000))
    packet = dict(v=1, r=revision, target=target, margin=margin, b=offsets, load=loads)
    return json.dumps(packet, separators=(',', ':'), allow_nan=False)


@state_trigger('sensor.sil_auto2_status.updated')
def sil_auto2_publish_inputs(**kwargs):
    status = hass.states.get('sensor.sil_auto2_status')
    if status is None or status.state not in ('ready', 'held', 'live'):
        return
    now = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
    payload = _auto2_inputs(status.attributes, now)
    if not payload or len(payload) > 768:
        return
    for topic in ('SolarLimiterTest/Input/Auto2', 'SolarLimiter/Input/Auto2'):
        try:
            service.call('mqtt', 'publish', topic=topic, payload=payload, qos=0, retain=False, blocking=True)
        except Exception:
            log.warning('[W] Auto2 input publish failed for %s', topic)
