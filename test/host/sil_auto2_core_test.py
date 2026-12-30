"""[MOCKED!] Exercise real Auto2 modules with a synthetic HA snapshot."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
path = ROOT / 'docs/home-assistant/sil_auto2_core.py'
spec = importlib.util.spec_from_file_location('observer', path)
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)
dispatch = app.module('sil_auto2_dispatch')
prices = app.module('sil_auto2_prices')
START = 21000 * app.DAY
ZONE = ZoneInfo('Europe/Berlin')


def frame(now):
    s = now//900*900
    data = {k:dict(status='ready', received_at=now, valid=True) for k in app.SOURCES}
    data['config'].update(maxOutputW=900, resOff=5, resOn=8, invEn=True)
    data['control'].update(diagnosticPlansAvailable=True, configuredMode='automatic', reserveOk=True,
                           chargeG=s, dischargeG=s, economic={'applied':True})
    data['assessment'].update(chargerW=400, bmsValid=True, chargerValid=True, fullCapacityAh=131.25,
                              availableWh=1000, soc=25)
    for k in ('charge','discharge'):
        data[k].update(t=s, g=s, pv=s, r=s, n=144, d=900, w=[0]*144)
    data['schedule'].update(t=s, r=now, lastPublishedAt=now, n=288, d=900, p=[170000]+[460000]*287,
                            o=[1]*96+[2]*192, tariff_aligned=True, held=False)
    data['pv'].update(forecast_start=s, forecast_w=[400]+[None]*143, revision=s)
    for k,v in dict(load='1010', meter='370', tariff='0.15', protect='none', alarm='0',
                    bms='ok', charger='fresh', in_ok='on', out_ok='on').items():
        data[k]['status']=v
    return data


class Integration(unittest.TestCase):
    def setUp(self):
        self.x = {}
        self.store = dict(since=START, days={}, profile={}, evidence={})

    def run_at(self, n, f=None, change=None):
        t = START+n
        return app.observe(self.x, self.store, f or frame(t), t, ZONE,
                           dispatch, prices.calibrate, change)

    def test_causal_comparison_and_ledger(self):
        status, _, plan, _ = self.run_at(0)
        self.assertEqual(status,'ready')
        self.assertEqual(len(plan['discharge']),144)
        self.assertIsNone(plan['solar'][1])
        self.assertEqual(plan['reasons'][0], 'shift')
        for n in range(60,901,60):
            status, info, _, results = self.run_at(n)
        day = results['day']
        self.assertEqual(day['quarters'],1)
        self.assertAlmostEqual(day['a_eur'],.650*.25*.15,delta=0.0000051)
        self.assertAlmostEqual(day['b_eur'],1.010*.25*.15,delta=0.0000051)
        self.assertAlmostEqual(day['meter_eur'],.640*.25*.15,delta=0.0000051)
        self.assertAlmostEqual(self.x['a']['wh'],1000)
        self.assertAlmostEqual(self.x['b']['wh'],1081)
        self.assertEqual(len(self.x['lots']),2)
        self.assertAlmostEqual(info['value_ct'],16.667)
        self.assertEqual(info['unstamped_wh'],1000)
        self.assertEqual(day['b_paid'],81)
        self.assertEqual(results['trial'],day)

    def test_gap_cannot_create_charge_or_savings(self):
        _, _, plan, _ = self.run_at(0)
        for minutes in range(1,181):
            f=frame(START+minutes*60)
            f['assessment']['bmsValid']=False
            f['assessment']['chargerValid']=False
            r, info, held, totals=self.run_at(minutes*60,f)
            self.assertEqual(r,'held')
            self.assertEqual(held['g'],plan['g'])
        self.assertFalse(totals['trial'])
        self.assertLessEqual(self.x['b']['wh'],1005.41)
        self.assertEqual(self.run_at(10860)[0],'ready')
        self.assertNotEqual(self.x['plan']['g'],START)

    def test_quarter_rollover_and_nighttime_residual_value(self):
        # [MOCKED!] Price and ESP publishers lag the observer by a few seconds.
        first = 22 * 3600
        for n in range(first, first + 901, 60):
            f = frame(START+n)
            if n == first:
                old = frame(START+n-10)
                for key in ('schedule', 'charge', 'discharge', 'control'):
                    f[key] = old[key]
            f['assessment']['chargerW'] = 0
            f['tariff']['status'] = '0.44'
            f['schedule']['p'] = [460000]*288
            status, info, _, results = self.run_at(n,f)
            self.assertEqual(status, 'ready')
            self.assertTrue(info['paired'])
        trial = results['trial']
        self.assertEqual(trial['quarters'], 1)
        self.assertAlmostEqual(trial['a_night'], 0)
        self.assertAlmostEqual(trial['b_night'], 225)
        self.assertAlmostEqual(trial['delta'], .099)
        # At a flat price the saving is entirely explained by a lower end stock.
        self.assertAlmostEqual(trial['residual'], -.099)
        self.assertAlmostEqual(trial['value'], 0)

    def test_one_missing_minute_excludes_whole_quarter_then_recovers(self):
        for n in range(0, 1801, 60):
            f = frame(START+n)
            if n == 480:
                f['meter']['status'] = 'unavailable'
            _, info, _, totals = self.run_at(n, f)
            if n == 900:
                self.assertEqual(info['skipped'], 1)
                self.assertFalse(totals['trial'])
        self.assertEqual(info['gap_seconds'], 60)
        self.assertEqual(totals['trial']['quarters'], 1)
        self.assertEqual(totals['last'], START + 900)
        self.assertEqual(len(self.store['profile']), 1)

    def test_expiry_and_denial(self):
        self.run_at(0)
        f=frame(START+60)
        f['out_ok']['status']='off'
        self.assertEqual(self.run_at(60,f)[0],'blocked')
        self.assertFalse(self.x['sample']['simulate'])
        self.assertEqual(self.run_at(144*900,frame(START))[0],'waiting')

    def test_rolling_load_uses_local_profile_at_utc_quarters(self):
        # Europe/Berlin skips an hour between these two UTC quarters.
        now = int(app.dt.datetime(2027,3,28,0,45,tzinfo=app.dt.timezone.utc).timestamp())
        self.store['profile'] = {'7':[100,700,400], '12':[15000], '13':[-120], '14':[None]}
        _, info, _, _ = self.run_at(now-START+30)
        profile = info['load_profile']
        self.assertEqual(len(profile), 96)
        self.assertEqual(profile[:4], [400,12000,0,900])
        self.assertTrue(all(type(w) is int for w in profile))

    def test_live_pauses_comparison_and_needs_new_generation_and_measurement(self):
        for n in range(0, 1201, 60):
            _, _, _, saved = self.run_at(n)
        f = frame(START+1260)
        f['control'].update(configuredMode='auto2', reason='active')
        f['charge']['w'][0] = 350
        f['discharge']['w'][0] = 20
        status, info, plan, totals = self.run_at(1260, f, ['margin',1])
        self.assertEqual(status,'live')
        self.assertEqual((info['reason'],info['auto_reason']), ('live','active'))
        self.assertTrue(info['live_plan'] and plan['active'])
        self.assertEqual((info['sim_charge'], info['sim_discharge']), (350,20))
        self.assertEqual((plan['charge'],plan['discharge']), (f['charge']['w'],f['discharge']['w']))
        self.assertEqual((plan['auto_charge'],plan['auto_discharge']),([None]*144,[None]*144))
        self.assertNotIn('b',self.x)
        self.assertEqual(saved, totals)
        f['charge']['g'] -= 1
        status, info, plan, _ = self.run_at(1320, f)
        self.assertEqual((status,info['live_plan'],plan),('live',False,{}))
        self.assertEqual(self.run_at(1500,f)[0], 'waiting')
        self.assertEqual(self.run_at(1560)[0], 'waiting')
        f = frame(START+1620)
        f['charge']['g'] = f['discharge']['g'] = START+1620
        f['control'].update(chargeG=START+1620,dischargeG=START+1620)
        f['assessment']['availableWh'] = None
        self.assertEqual(self.run_at(1620,f)[0], 'waiting')
        f['assessment']['availableWh'] = 550
        status, info, plan, totals = self.run_at(1650,f)
        self.assertEqual((status,info['margin']),('ready',6))
        self.assertEqual((self.x['a']['wh'],self.x['b']['wh']),(550,550))
        self.assertNotIn('active',plan)
        for n in range(1680,1801,60):
            _, _, _, totals = self.run_at(n,f)
        self.assertEqual(totals['trial']['quarters'],1)

    def test_live_uses_current_quarter_or_available_controller_fields_only(self):
        f = frame(START)
        f['control'].update(configuredMode='auto2', chargeW=47)
        for key in ('charge','discharge'):
            f[key]['t'] -= 900
        f['charge']['w'][1] = 50
        f['charge']['w'][55] = None  # Unknown night PV is common.
        f['discharge']['w'][1] = 320
        _, info, plan, _ = self.run_at(0,f)
        self.assertEqual((plan['t'],info['sim_charge'],info['sim_discharge']), (START-900,50,320))
        self.assertIsNone(plan['charge'][55])
        f['discharge']['w'][1] = None
        _, info, plan, _ = self.run_at(60,f)
        self.assertEqual((plan,info['sim_charge'],info['sim_discharge']), ({},47,None))

    def test_live_charge_uses_observed_inventory_not_projected_energy(self):
        for n, wh, solar in [(0, 1000, 400), (60, 1003, 1800), (120, 1009, 0)]:
            f = frame(START+n)
            f['control'].update(configuredMode='auto2')
            f['assessment'].update(availableWh=wh, chargerW=solar)
            _, info, _, totals = self.run_at(n, f)
        self.assertEqual(info['unstamped_wh'], 1000)
        self.assertEqual(info['free_wh'], 6)
        self.assertEqual(info['value_ct'], 5.556)
        self.assertFalse(totals['trial'])
        f = frame(START+600)
        f['control'].update(configuredMode='auto2')
        f['assessment']['availableWh'] = 1014
        _, info, _, _ = self.run_at(600, f)
        self.assertEqual((info['unstamped_wh'],info['free_wh']), (1005,6))

    def test_live_learns_household_profile_without_settling_either_model(self):
        for n in range(0,1801,60):
            f = frame(START+n)
            f['control']['configuredMode']='auto2'
            if n==480:
                f['load']['status']='unavailable'
            status, _, _, totals = self.run_at(n,f)
            self.assertEqual(status,'live')
        self.assertFalse(totals['trial'])
        self.assertNotIn('last_settled',self.store)
        self.assertEqual(self.store['profile'],{app.clock_key(START+900,ZONE):[1010]})

    def test_live_plan_publication_settings_and_restart_fence(self):
        f = frame(START)
        f['control']['configuredMode']='auto2'
        hass=SimpleNamespace(config=SimpleNamespace(time_zone='Europe/Berlin'))
        temp=ROOT/'.Temp'/'test'
        temp.mkdir(exist_ok=True,parents=True)
        with tempfile.TemporaryDirectory(dir=temp) as root, patch.object(app,'snapshot',return_value=f), \
                patch.object(app,'import_prices',return_value=({},3)):
            resume, status, _, plan, _ = app.tick(hass,None,START,root)
            self.assertTrue(plan['active'])
            resume, status, info, plan, _ = app.tick(hass,resume,START+60,root,['target',5])
            self.assertEqual((status,info['target'],plan), ('live',85,None))
            f['control']['configuredMode']='automatic'
            resume, status, _, plan, _ = app.tick(hass,None,START+120,root)
            self.assertEqual((status,plan), ('waiting',None))
            f.update(frame(START+900))
            _, status, info, plan, _ = app.tick(hass,resume,START+900,root)
            self.assertEqual((status,info['target'],plan['g']),('ready',85,START+900))

    def test_out_of_epoch_and_missing_schedule(self):
        f=frame(START)
        f['charge']['g']-=1
        self.assertEqual(self.run_at(0,f)[0],'waiting')
        self.assertEqual(self.run_at(60)[0],'ready')
        g=self.x['plan']['g']
        f=frame(START+900)
        f['schedule'].update(held=True)
        self.assertEqual(self.run_at(900,f)[0],'held')
        self.assertEqual(self.x['plan']['g'],g)
        self.assertFalse(self.store['days'])

    def test_restart_stores_evidence_not_virtual_battery(self):
        f=frame(START)
        hass=SimpleNamespace(config=SimpleNamespace(time_zone='Europe/Berlin'))
        temp=ROOT/'.Temp'/'test'
        temp.mkdir(exist_ok=True,parents=True)
        with tempfile.TemporaryDirectory(dir=temp) as root, patch.object(app,'snapshot',return_value=f), \
                patch.object(app,'import_prices',return_value=({},3)) as history:
            resume,status,info,p,_=app.tick(hass,None,START,root)
            self.assertEqual(info['bootstrapped'],3)
            self.assertEqual(status,'ready')
            resume,_,info,p,_=app.tick(hass,resume,START+60,root,['target',5])
            self.assertEqual(p['target'],85)
            self.assertGreater(json.loads(resume)['session']['b']['wh'],1000)
            disk=json.loads((Path(root)/'comparison.json').read_text())
            self.assertNotIn('session',disk)
            self.assertNotIn('plan',disk)
            self.assertIn('pending',disk['evidence'])
            resume,_,info,p,_=app.tick(hass,None,START+120,root)
            self.assertEqual(info['target'],85)
            self.assertEqual(json.loads(resume)['session']['b']['wh'],1000)
            self.assertEqual(history.call_count,1)

    def test_no_command_api(self):
        script=(path.parent/'sil_auto2.py').read_text()
        for code in ('service.call(', 'mqtt.publish(', 'hass.services.', 'switch.turn_', 'select.select_'):
            self.assertNotIn(code,script)
        for line in script.splitlines():
            if 'state.set(' in line:
                self.assertIn("state.set('sensor.sil_auto2_",line)

    def test_explicit_free_and_paid_mix(self):
        lots=[]
        for _ in range(3):
            app.lots_update(lots,START,dict(discharge=0, free=1, paid=3),.18,1/60)
        self.assertEqual(len(lots),2)
        self.assertEqual(sum(r[1] for r in lots),12)
        app.lots_update(lots,START+900,dict(discharge=40, free=0, paid=0),.40,.25)
        self.assertAlmostEqual(sum(r[1] for r in lots),2)


if __name__ == '__main__':
    unittest.main()
