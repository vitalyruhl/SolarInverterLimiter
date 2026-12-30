"""SIL Auto2 comparison and live view. A separate service supplies planner inputs."""
import datetime

_runtime = None


@pyscript_executor
def _observer(hass_obj, previous, now, change):
    import importlib.util
    path = '/config/pyscript/modules/sil_auto2_core.py'
    spec = importlib.util.spec_from_file_location('sil_auto2_core', path)
    core = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(core)
    return core.tick(hass_obj, previous, now, '/config/data/sil_auto2', change)


def _refresh(change=None):
    global _runtime
    task.unique('sil_auto2_observer', kill_me=True)
    now = int(datetime.datetime.now(datetime.timezone.utc).timestamp())
    if not change and now % 60 < 4:
        now -= now % 60
    try:
        resume, status, info, plan, totals = _observer(hass, _runtime, now, change)
        _runtime = resume
        if plan is not None:
            state.set('sensor.sil_auto2_plan', value=plan['g'], new_attributes=plan)
        elif status in ('waiting', 'blocked') or (status == 'live' and not info.get('live_plan')):
            state.set('sensor.sil_auto2_plan', value='waiting', new_attributes={})
        if not state.exist('sensor.sil_auto2_comparison') or state.getattr('sensor.sil_auto2_comparison') != totals:
            state.set('sensor.sil_auto2_comparison', value=totals['trial'].get('quarters', 0), new_attributes=totals)
        state.set('sensor.sil_auto2_status', value=status, new_attributes=info)
    except Exception as exc:
        log.error('Auto2 observation failed during local calculation: %s', type(exc).__name__)
        state.set('sensor.sil_auto2_status', value='error', new_attributes={'updated': now, 'error_type': type(exc).__name__})


@time_trigger('startup', 'cron(* * * * *)')
def sil_auto2_tick(**kwargs):
    _refresh()


@service
def sil_auto2_adjust(key=None, step=None, **kwargs):
    """Adjust Auto2 planning inputs in the simulation and the selected ESP planner."""
    if (key == 'target' and step in (-5, 5)) or (key == 'margin' and step in (-1, 1)):
        _refresh([key, int(step)])
