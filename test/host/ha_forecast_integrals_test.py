"""Offline regression checks for the curated future DC energy comparison."""
import importlib.util
from pathlib import Path
import unittest
import ast
import sys
import json
from contextlib import contextmanager
from uuid import uuid4
from unittest.mock import patch
from types import SimpleNamespace
from datetime import datetime
from zoneinfo import ZoneInfo

sys.dont_write_bytecode=True
spec=importlib.util.spec_from_file_location('core',Path(__file__).resolve().parents[2]/'docs'/'home-assistant'/'sil-planner-shadow-core.py')
core=importlib.util.module_from_spec(spec);spec.loader.exec_module(core)

def make_fixture_directory():
    root=Path(__file__).resolve().parents[2]/'.Temp'/'test'
    root.mkdir(parents=True,exist_ok=True)
    directory=root/('ha-forecast-'+uuid4().hex)
    directory.mkdir()
    return directory

@contextmanager
def fixture_directory():
    # The unique workspace is retained as test evidence; unrelated data is never removed.
    yield make_fixture_directory()

class IntegralTests(unittest.TestCase):
    def test_partial_edges_and_energy(self):
        result=core.integrate_future(0,900,[1000]*4,450,3150)
        self.assertAlmostEqual(result['kwh'],.75)
        self.assertEqual(result['coveredSeconds'],2700)
    def test_null_is_missing_but_zero_is_known(self):
        result=core.integrate_future(0,900,[0,None,1000],0,3600)
        self.assertEqual(result['coveredSeconds'],1800)
        self.assertEqual(result['missingSeconds'],1800)
        self.assertEqual(result['kwh'],.25)
    def test_partial_horizon_keeps_covered_energy(self):
        result=core.integrate_future(0,900,[1000]*144,123,123+36*3600)
        self.assertAlmostEqual(result['kwh'],36-123/3600,places=6)
        self.assertEqual(result['missingSeconds'],123)
    def test_day_boundaries_follow_dst(self):
        zone=ZoneInfo('Europe/Berlin')
        for day,hours in [('2026-03-29',23),('2026-10-25',25)]:
            start=int(datetime.fromisoformat(day).replace(tzinfo=zone).timestamp())
            result=core.integrate_future(start,900,[1000]*int(hours*4),start,start+hours*3600)
            self.assertEqual(len(result['days']),1)
            self.assertEqual(result['days'][0]['kwh'],hours)
            self.assertTrue(result['days'][0]['fullDay'])
    def test_invalid_values_do_not_become_zero(self):
        result=core.integrate_future(0,900,[True,-1,float('nan'),None],0,3600)
        self.assertIsNone(result['kwh'])
        self.assertEqual(result['coveredSeconds'],0)
    def test_wire_requires_same_complete_snapshot_and_applies_calibration(self):
        start=1793997000
        frame={'v':2,'s':start,'r':start,'t':start,'d':900,'n':2,'k':0,'g':start,'e':start+1800,'f':1100,'c':14,'a':0,'q':'calibrated','o':'forecast_solar','p':[1000,None],'x':[0,1]}
        result=core.pv_snapshot([frame],start+100)
        self.assertEqual(result['values'],[1100,None])
        with self.assertRaises(ValueError):core.pv_snapshot([frame],start+1800)
        with self.assertRaises(ValueError):core.pv_snapshot([dict(frame,n=25)],start+100)
        with self.assertRaises(ValueError):core.pv_snapshot([dict(frame,x=[False,True])],start+100)
    def test_stale_or_wrong_pv_plan_withheld(self):
        plan={'v':1,'valid':True,'g':1000,'r':123,'pv':900,'t':900,'d':900,'n':2,'w':[1000,1000]}
        self.assertIsNone(core.charge_snapshot(plan,1181,900,plan))
        self.assertIsNone(core.charge_snapshot(plan,1000,901,plan))
        self.assertEqual(core.charge_snapshot(plan,1000,900,plan)['values'],[1000,1000])

    def test_all_integrals_share_window_and_independent_plan_validity(self):
        start=1793997000
        frame={'v':2,'s':start,'r':start,'t':start,'d':900,'n':2,'k':0,'g':start,'e':start+1800,'f':1000,'c':0,'a':0,'q':'uncalibrated','o':'forecast_solar','p':[1000,0],'x':[0,0]}
        plan={'v':1,'valid':True,'g':start,'r':123,'pv':start,'t':start,'d':900,'n':2,'w':[500,0]}
        result=core.future_energy([frame],plan,{},start+100,plan,{})
        for name in ('pv','production'):
            self.assertEqual(result[name]['start'],start+100)
            self.assertEqual(result[name]['end'],start+100+129600)
        self.assertIsNone(result['test'])
        self.assertAlmostEqual(result['pv']['kwh'],2*result['production']['kwh'],places=6)

    def test_live_generation_binding_after_reconnect(self):
        plan={'v':1,'valid':True,'g':1000,'r':123,'pv':900,'t':900,'d':900,'n':2,'w':[1000,0]}
        status={'chargeG':1000,'dischargeG':1000,'diagnosticPlansAvailable':True,
                'received_at':1300,'diagnosticPlansRetained':True}
        held=core.charge_snapshot(plan,1300,900,plan,status)
        self.assertEqual((held['generatedAt'],held['retained']),(1000,True))
        for bad in (dict(status,received_at=1119),dict(status,chargeG=0),dict(status,dischargeG=999),
                    dict(status,diagnosticPlansAvailable=False)):
            self.assertIsNone(core.charge_snapshot(plan,1300,900,plan,bad))
        self.assertIsNone(core.charge_snapshot(plan,1300,900,dict(plan,r=321),status))
        self.assertIsNone(core.charge_snapshot(plan,2700,900,plan,dict(status,received_at=2700)))

    def test_whole_day_is_only_claimed_with_complete_coverage(self):
        zone=ZoneInfo('Europe/Berlin')
        start=int(datetime(2026,11,7,tzinfo=zone).timestamp())
        day=core.integrate_future(start,900,[0]*96,start,start+86400)['days'][0]
        self.assertTrue(day['fullDay'] and day['complete'])
        self.assertEqual(day['kwh'],0)
        gap=core.integrate_future(start,900,[0]*95,start,start+86400)['days'][0]
        self.assertTrue(gap['fullDay'])
        self.assertFalse(gap['complete'])
        self.assertEqual(gap['missingSeconds'],900)

    def test_charge_requires_own_price_context_not_other_controller(self):
        plan={'v':1,'valid':True,'g':1000,'r':123,'pv':900,'t':900,'d':900,'n':2,'w':[1000,1000]}
        for context in (None,dict(plan,r=124),dict(plan,g=800),dict(plan,pv=901),dict(plan,valid=False)):
            self.assertIsNone(core.charge_snapshot(plan,1000,900,context))
        missing=dict(plan);missing.pop('r')
        self.assertIsNone(core.charge_snapshot(missing,1000,900,plan))

class EnergyLifecycleTests(unittest.TestCase):
    def run_tick(self,withdraw=False,invalid_budget=False):
        """Execute the actual timer with a synthetic HA state store and no transport."""
        root=Path(__file__).resolve().parents[2]
        tree=ast.parse((root/'docs/home-assistant/sil-planner-shadow-pyscript.py').read_text(encoding='utf-8'))
        tick=next(node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=='sil_shadow_energy_tick')
        tick.decorator_list=[]
        now=1793997000
        plan={'v':1,'valid':True,'g':now,'r':now-60,'pv':now,'t':now,'d':900,'n':2,'w':[500,0]}
        packet={'v':2,'s':now,'r':now,'t':now,'d':900,'n':2,'k':0,'g':now,'e':now+1800,'f':1000,'c':0,'a':0,'q':'uncalibrated','o':'forecast_solar','p':[1000,0],'x':[0,0]}
        entity=lambda status,attributes:SimpleNamespace(state=status,attributes=attributes)
        store={'sensor.sil_shadow_charge_plan':entity('input_blocked',plan),
               'sensor.sil_shadow_discharge_budget':entity('input_blocked',dict(plan,valid=not invalid_budget)),
               'sensor.sil_shadow_price_input':entity('blocked' if withdraw else 'ready',{'r':now,'lastPublishedAt':now}),
               'sensor.sil_shadow_assessment':entity('ready',{'valid':True,'g':now,'priceRevision':now})}
        result=[]
        ns={'datetime':SimpleNamespace(datetime=SimpleNamespace(now=lambda zone:SimpleNamespace(timestamp=lambda:now)),timezone=SimpleNamespace(utc=None)),
            'task':SimpleNamespace(unique=lambda *args,**kwargs:None),
            'hass':SimpleNamespace(states=SimpleNamespace(get=store.get)),
            'state':SimpleNamespace(set=lambda entity_id,**kwargs:result.append(kwargs)),
            '_shadow_energy_snapshot':lambda prod,test,pc,tc,t,ps,ts:core.future_energy([packet],prod,test,t,pc,tc,ps,ts)}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[tick],type_ignores=[])),'energy_tick','exec'),ns)
        ns['sil_shadow_energy_tick']()
        return result[0]['new_attributes']

    def test_newer_soft_heartbeat_does_not_erase_valid_own_plan(self):
        result=self.run_tick()
        self.assertEqual(result['test']['kwh'],.125)
        self.assertEqual(result['test']['priceRevision'],1793996940)

    def test_withdrawal_or_invalid_own_budget_withholds_energy(self):
        self.assertIsNone(self.run_tick(withdraw=True)['test'])
        self.assertIsNone(self.run_tick(invalid_budget=True)['test'])

class ProductionCacheTests(unittest.TestCase):
    def test_production_reader_never_fetches_or_changes_request_gate(self):
        with fixture_directory() as directory:
            path=Path(directory)/'cache.json'
            cache={'response':{},'fetched_at':1000,'next_request_at':4600,'refresh_failed':False}
            path.write_text(json.dumps(cache));before=path.read_bytes()
            with patch.object(core,'prepare',return_value={'frames':['unchanged']}),patch.object(core,'fetch_provider',side_effect=AssertionError('No extra provider request')):
                result=core.production_from_cache([],{},1100,path)
            self.assertEqual(result['frames'],['unchanged'])
            self.assertEqual(result['providerAgeS'],100)
            self.assertEqual(path.read_bytes(),before)

    def test_production_reader_rejects_expired_and_failed_cache(self):
        with fixture_directory() as directory:
            path=Path(directory)/'cache.json'
            with self.assertRaises(ValueError):core.production_from_cache([],{},5501,path)
            for cache in ({'response':{},'fetched_at':1000},{'response':{},'fetched_at':5500,'refresh_failed':True},
                          {'response':{},'fetched_at':6000},[]):
                path.write_text(json.dumps(cache))
                with self.assertRaises(ValueError):core.production_from_cache([],{},5501,path)

    def test_production_reader_keeps_exact_tariff_alignment_requirement(self):
        with fixture_directory() as directory:
            path=Path(directory)/'cache.json'
            path.write_text(json.dumps({'response':{},'fetched_at':1000,'next_request_at':4600}))
            with patch.object(core,'prepare',side_effect=ValueError('tariff_alignment_mismatch')):
                with self.assertRaisesRegex(ValueError,'tariff_alignment_mismatch'):
                    core.production_from_cache([],{},1100,path)

class ProductionLifecycleTests(unittest.TestCase):
    def namespace(self,blocked=False,overlap=False,directory=None):
        # [MOCKED!] No HA, MQTT, provider requests or production files.
        root=Path(__file__).resolve().parents[2]
        script=(root/'docs/home-assistant/sil-planner-shadow-pyscript.py').read_text(encoding='utf-8')
        names=['_production_withdraw','_held_attributes','sil_production_publish_prices','_shadow_display_status',
               '_shadow_withdraw','sil_shadow_publish_prices','_price_reference','_price_deferred','_publish_price_frames']
        if directory is not None:
            script=script.replace('/config/pyscript/modules/sil_planner_shadow_core.py',Path(core.__file__).as_posix())
            script=script.replace('/config/data/sil_planner_shadow/',directory.as_posix()+'/')
            names.extend(['_production_prepare','_shadow_prepare','sil_shadow_tick','_refresh_shadow_display'])
        tree=ast.parse(script)
        functions=[node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name in names]
        for node in functions:node.decorator_list=[]
        now=1793997000;calls=[]
        entity=lambda value,attributes:SimpleNamespace(state=value,attributes=attributes)
        store={'sensor.sil_shadow_price_input':entity('blocked',{}),'sensor.sil_shadow_config':entity('invalid',{}),
               'sensor.sil_shadow_assessment':entity('unavailable',{})}
        def prepared(*args):
            if blocked:raise ValueError('provider_resolution')
            return {'frames':['origin-aware raw v2'],'n':288,'r':now,'providerAgeS':20,'originMarket':1,'originForecast':287,'originUnknown':0}
        entry=SimpleNamespace(domain='epex_spot',data={'source':'Energyforecast.de','market_area':'de','token':'synthetic_token'},
                              options={'duration':15,'absolute_surcharge':0,'percentage_surcharge':0,'tax':0})
        def unique(name,**kwargs):
            self.assertTrue(kwargs.get('kill_me'))
            if overlap:raise RuntimeError('Overlapping invocation cancelled')
        ns={'datetime':SimpleNamespace(datetime=SimpleNamespace(now=lambda zone:SimpleNamespace(timestamp=lambda:now)),timezone=SimpleNamespace(utc=None)),
            'json':json,'task':SimpleNamespace(unique=unique),'OBSERVERS':{},
            'SOURCE_ENTRY':'synthetic_entry','REFERENCE_ENTITY':'synthetic_reference',
            'PRODUCTION_TOPIC':'SolarLimiter/Input/PriceSchedule','TEST_TOPIC':'SolarLimiterTest/Input/PriceSchedule',
            'hass':SimpleNamespace(config_entries=SimpleNamespace(async_get_entry=lambda _:entry),
                states=SimpleNamespace(get=store.get),
                data={'epex_spot':{'synthetic_entry':SimpleNamespace(last_update_success=True)}}),
            'state':SimpleNamespace(set=lambda entity_id,value,new_attributes:store.update({entity_id:entity(value,new_attributes)})),
            'service':SimpleNamespace(call=lambda *args,**kwargs:calls.append(kwargs)),
            '_production_prepare':prepared,'_shadow_prepare':prepared,'_shadow_cache_evidence':lambda now:{}}
        store['synthetic_reference']=entity('ready',{'data':[]})
        exec(compile(ast.fix_missing_locations(ast.Module(body=functions,type_ignores=[])),'production_lifecycle','exec'),ns)
        return ns,store,calls

    def test_test_offline_or_invalid_does_not_block_production(self):
        ns,store,calls=self.namespace()
        result=ns['sil_production_publish_prices']()
        self.assertEqual(result['published_chunks'],1)
        self.assertEqual(store['sensor.sil_production_price_input'].state,'ready')
        self.assertEqual(calls[0]['topic'],'SolarLimiter/Input/PriceSchedule')
        self.assertEqual(calls[0]['qos'],1)
        self.assertFalse(calls[0]['retain'])
        self.assertEqual(calls[0]['payload'],'origin-aware raw v2')

    def test_production_resolution_failure_withdraws_only_production(self):
        ns,store,calls=self.namespace(blocked=True)
        original=store['sensor.sil_shadow_price_input']
        result=ns['sil_production_publish_prices']()
        self.assertEqual(result['withdrawMessages'],1)
        self.assertIs(store['sensor.sil_shadow_price_input'],original)
        self.assertEqual(calls[0]['topic'],'SolarLimiter/Input/PriceSchedule')
        self.assertEqual(json.loads(calls[0]['payload'])['n'],0)

    def test_test_withdraw_cannot_withdraw_production(self):
        ns,store,calls=self.namespace()
        ns['sil_production_publish_prices']();original=store['sensor.sil_production_price_input'];calls.clear()
        ns['_shadow_withdraw'](1793997001)
        self.assertIs(store['sensor.sil_production_price_input'],original)
        self.assertEqual([call['topic'] for call in calls],['SolarLimiterTest/Input/PriceSchedule'])

    def test_production_overlap_guard_precedes_any_publish(self):
        ns,_,calls=self.namespace(overlap=True)
        with self.assertRaises(RuntimeError):ns['sil_production_publish_prices']()
        self.assertEqual(calls,[])

    def test_partial_publish_never_follows_up_with_a_withdrawal(self):
        ns,store,calls=self.namespace()
        ns['_production_prepare']=lambda *args:{'frames':['first','next']}
        def partial(*args,**kwargs):
            calls.append(kwargs['payload'])
            if len(calls)==2:raise OSError()
        ns['service'].call=partial
        result=ns['sil_production_publish_prices']()
        self.assertEqual((result['published_chunks'],result['reason'],result['withdrawSent']),(1,'publish_failed',False))
        self.assertEqual(calls,['first','next'])
        self.assertEqual(store['sensor.sil_production_price_input'].state,'stale')

    def test_existing_cache_maintenance_path_ignores_test_device_health(self):
        ns,store,calls=self.namespace()
        result=ns['sil_shadow_publish_prices']()
        self.assertEqual(result['published_chunks'],1)
        self.assertEqual(store['sensor.sil_shadow_price_input'].state,'ready')
        self.assertEqual(calls[0]['topic'],'SolarLimiterTest/Input/PriceSchedule')

class PriceOutageTests(unittest.TestCase):
    def setUp(self):
        # [MOCKED!] Run the real executor bodies against separate synthetic files.
        self.directory=make_fixture_directory()
        self.ns,self.store,self.calls=ProductionLifecycleTests().namespace(directory=self.directory)
        self.now=1793997000
        self.ns['datetime'].datetime.now=lambda zone:SimpleNamespace(timestamp=lambda:self.now)
        self.source=self.ns['hass'].data['epex_spot']['synthetic_entry']
        self.entry=self.ns['hass'].config_entries.async_get_entry('synthetic_entry')
        self.reference=self.store['synthetic_reference']
        self.publish=self.ns['sil_production_publish_prices']
        self.sensor='sensor.sil_production_price_input'
        self.cache=self.directory/'provider-cache.json'
        self.hold=self.directory/'last-good-production.json'
        network=patch('urllib.request.urlopen',side_effect=AssertionError('No network'))
        self.http=network.start()
        self.addCleanup(network.stop)
        self.addCleanup(self.http.assert_not_called)
        self.align()

    def align(self):
        rows=[];reference=[]
        for index in range(24):
            slot=self.now//900*900+index*900
            start,end=[core.dt.datetime.fromtimestamp(t,core.dt.timezone.utc).isoformat() for t in (slot,slot+900)]
            rows.append({'start':start,'end':end,'price':index/100,'price_origin':'market'})
            reference.append({'start_time':start,'end_time':end,'price_per_kwh':index/100})
        self.reference.attributes['data']=reference
        self.cache.write_text(json.dumps({'response':{'forecast':{'data':rows}},'fetched_at':self.now,
                                          'next_request_at':self.now+3600,'refresh_failed':False}))
        self.assertFalse(self.publish()['held'])
        self.calls.clear()

    def test_reference_loss_holds_only_original_covered_slots_until_fresh_alignment(self):
        original=self.hold.read_bytes()
        self.now+=2*3600
        self.reference.state='unavailable'
        self.assertTrue(self.publish()['held'])
        self.assertEqual(self.store[self.sensor].attributes['heldReason'],'reference_unavailable')
        self.assertEqual(json.loads(self.calls[0]['payload'])['p'][0],80000)
        self.reference.state='ready'
        self.source.last_update_success=False
        self.now+=3600
        self.assertTrue(self.publish()['held'])
        attrs=self.store[self.sensor].attributes
        self.assertEqual((attrs['heldReason'],attrs['heldAgeS']),('reference_coordinator',10800))
        self.assertEqual(self.hold.read_bytes(),original)
        self.calls.clear()
        self.now+=1
        result=self.publish()
        self.assertFalse(result['withdrawSent'])
        self.assertEqual((self.store[self.sensor].state,result['published_chunks'],self.calls),('stale',0,[]))
        self.source.last_update_success=True
        self.align()
        self.assertNotEqual(self.hold.read_bytes(),original)

    def test_expired_provider_and_legacy_unbound_hold_do_not_revoke_sil_input(self):
        legacy=json.loads(self.hold.read_text())
        self.hold.write_text(json.dumps({key:legacy[key] for key in ('r','t','p','o')}))
        self.now+=core.MAX_SOURCE_AGE+1
        result=self.publish()
        self.assertEqual((result['reason'],result['withdrawMessages'],self.calls),('provider_cache_expired',0,[]))
        self.assertEqual(self.store[self.sensor].state,'stale')

    def test_failed_refresh_then_insufficient_coverage_never_refreshes_hold_age(self):
        self.now+=900
        self.cache.write_text(json.dumps({'refresh_failed':True}))
        self.assertTrue(self.publish()['held'])
        self.assertEqual(self.store[self.sensor].attributes['heldReason'],'provider_cache_unavailable')
        self.calls.clear()
        short=json.loads(self.hold.read_text())
        short.update(p=short['p'][:2],o=short['o'][:2])
        self.hold.write_text(json.dumps(short))
        self.assertTrue(self.publish()['deferred'])
        self.assertEqual(self.calls,[])
        self.assertNotIn('r',self.store[self.sensor].attributes)

    def test_source_or_tariff_change_never_reuses_old_prices(self):
        self.reference.state='unknown'
        self.entry.options['tax']=1
        self.assertTrue(self.publish()['withdrawSent'])
        self.entry.data['market_area']='other'
        self.assertTrue(self.publish()['withdrawSent'])
        self.assertEqual([json.loads(call['payload'])['n'] for call in self.calls],[0,0])

    def test_broken_resolution_domain_and_reference_change_are_hard_failures(self):
        self.entry.options['duration']=60
        self.assertEqual(self.publish()['reason'],'provider_resolution')
        self.entry.options['duration']=15
        self.ns['REFERENCE_ENTITY']='different_reference'
        self.assertEqual(self.publish()['reason'],'source_context_changed')
        self.entry.domain='other'
        self.assertEqual(self.publish()['reason'],'source_identity')
        self.assertEqual([json.loads(call['payload'])['n'] for call in self.calls],[0,0,0])

    def test_shadow_resume_never_sends_withdrawal_before_hold_or_when_no_hold(self):
        self.ns['sil_shadow_publish_prices']()
        self.calls.clear()
        self.now+=600
        self.source.last_update_success=False
        self.ns['sil_shadow_tick']()
        self.assertEqual([json.loads(call['payload'])['n'] for call in self.calls],[24])
        self.assertEqual(self.calls[0]['topic'],'SolarLimiterTest/Input/PriceSchedule')
        self.calls.clear()
        self.now+=core.HOLD_MAX_AGE
        self.ns['sil_shadow_tick']()
        self.assertEqual(self.calls,[])
        self.assertEqual(self.store['sensor.sil_shadow_price_input'].state,'stale')

class LastGoodHoldTests(unittest.TestCase):
    def setUp(self):
        self.path=make_fixture_directory()/'last-good.json'
        self.start=1793997000
        self.good=lambda:core._snapshot(list(range(200)),[1]*200,self.start,self.start+10)

    def mismatch(self):
        raise ValueError(f'tariff_alignment_mismatch:{self.start}:0.416683:0.408998')

    def test_mismatch_reissues_last_good_prices_trimmed_with_fresh_revision(self):
        core.with_last_good(self.good,self.start+10,self.path)
        now=self.start+3600+5
        held=core.with_last_good(self.mismatch,now,self.path)
        self.assertTrue(held['held'])
        self.assertEqual(held['heldSince'],self.start+10)
        self.assertTrue(held['heldError'].startswith('tariff_alignment_mismatch'))
        self.assertEqual((held['r'],held['t'],held['n'],held['p'][0]),(now,self.start+3600,196,4))
        first=json.loads(held['frames'][0])
        self.assertEqual((first['r'],first['t'],first['n'],first['p'][0]),(now,self.start+3600,196,4))

    def test_hold_expires_and_original_error_is_raised(self):
        core.with_last_good(self.good,self.start+10,self.path)
        with self.assertRaisesRegex(ValueError,'tariff_alignment_mismatch'):
            core.with_last_good(self.mismatch,self.start+10+core.HOLD_MAX_AGE+1,self.path)

    def test_without_last_good_the_error_is_raised(self):
        with self.assertRaisesRegex(ValueError,'tariff_alignment_mismatch'):
            core.with_last_good(self.mismatch,self.start,self.path)

    def test_fresh_success_replaces_held_state(self):
        core.with_last_good(self.good,self.start+10,self.path)
        fresh=core.with_last_good(lambda:core._snapshot([7,8],[2,2],self.start+900,self.start+900),self.start+900,self.path)
        self.assertFalse(fresh['held'])
        held=core.with_last_good(self.mismatch,self.start+905,self.path)
        self.assertEqual((held['p'],held['heldSince']),([7,8],self.start+900))

    def test_held_production_exposes_only_fixed_reason(self):
        ns,store,calls=ProductionLifecycleTests().namespace()
        held=core._snapshot([1,2],[1,1],1793997000,1793997000)
        held.update(held=True,heldSince=1793996000,heldAgeS=1000,heldError='tariff_alignment_mismatch:1:0.4:0.5')
        ns['_production_prepare']=lambda *args:dict(held)
        result=ns['sil_production_publish_prices']()
        attributes=store['sensor.sil_production_price_input'].attributes
        self.assertTrue(result['held'])
        self.assertEqual(store['sensor.sil_production_price_input'].state,'ready')
        self.assertEqual(attributes['heldReason'],'tariff_alignment_mismatch')
        self.assertNotIn('heldError',attributes)
        self.assertEqual(json.loads(calls[0]['payload'])['n'],2)

class ShadowInputBindingTests(unittest.TestCase):
    def test_display_status_handles_out_of_order_frames_and_restart(self):
        ns,_,_=ProductionLifecycleTests().namespace()
        display=ns['_shadow_display_status']
        frame={'valid':True,'g':1000}
        state=SimpleNamespace(state='ready',attributes={'dischargeG':1000,'received_at':1300,'diagnosticPlansRetained':True})
        self.assertEqual(display(frame,'dischargeG',state,1300),'held')
        self.assertEqual(display(frame,'dischargeG',state,1481),'stale')
        self.assertEqual(display(dict(frame,g=1001),'dischargeG',state,1300),'unavailable')
        state.attributes['dischargeG']=0
        self.assertEqual(display(frame,'dischargeG',state,1300),'unavailable')
        self.assertIsNone(display(frame,'dischargeG',None,1300))

    def matches(self,revision,attributes,now=1793997060,state='ready'):
        root=Path(__file__).resolve().parents[2]
        tree=ast.parse((root/'docs/home-assistant/sil-planner-shadow-pyscript.py').read_text(encoding='utf-8'))
        function=next(node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=='_shadow_input_matches')
        source=SimpleNamespace(state=state,attributes=attributes)
        ns={'REVISION_GRACE_S':60,'hass':SimpleNamespace(states=SimpleNamespace(get=lambda _:source))}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[function],type_ignores=[])),'input_binding','exec'),ns)
        return ns['_shadow_input_matches']({'priceRevision':revision},now)

    def test_preceding_revision_is_accepted_only_briefly_after_republish(self):
        attributes={'r':1793997050,'previousR':1793996990,'lastPublishedAt':1793997050}
        self.assertTrue(self.matches(1793997050,attributes))
        self.assertTrue(self.matches(1793996990,attributes))
        self.assertFalse(self.matches(1793996990,attributes,now=1793997111))
        self.assertFalse(self.matches(1793996930,attributes))
        self.assertFalse(self.matches(None,dict(attributes,previousR=None)))
        self.assertFalse(self.matches(1793996990,attributes,state='blocked'))

    def test_shadow_publish_records_preceding_ready_revision(self):
        ns,store,calls=ProductionLifecycleTests().namespace()
        store['sensor.sil_shadow_price_input']=SimpleNamespace(state='ready',attributes={'r':1793996940})
        ns['_shadow_prepare']=lambda *args:{'frames':['f'],'n':2,'r':1793997000,'originMarket':0,'originForecast':2,'originUnknown':0}
        ns['sil_shadow_publish_prices']()
        self.assertEqual(store['sensor.sil_shadow_price_input'].attributes['previousR'],1793996940)

if __name__=='__main__':unittest.main()
