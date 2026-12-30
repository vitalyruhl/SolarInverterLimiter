"""[MOCKED!] Execute the Auto2 Pyscript publisher with synthetic HA state and MQTT."""
import json
from pathlib import Path
from types import SimpleNamespace
import unittest


SCRIPT = Path(__file__).resolve().parents[2] / 'docs/home-assistant/sil_auto2_inputs.py'
NOW = 21000 * 86400


class Publisher(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.attrs = dict(updated=NOW, target=80, margin=5, load_profile=[900]*96,
                          bands=[{'offset':v} for v in (-2.2113, -3, -3)])
        self.status = SimpleNamespace(state='ready', attributes=self.attrs)
        triggers = []
        self.service = SimpleNamespace(call=lambda *args, **kw: self.calls.append((args,kw)))
        ns = dict(state_trigger=lambda name: lambda func: triggers.append((name,func)),
                  hass=SimpleNamespace(states=SimpleNamespace(get={'sensor.sil_auto2_status':self.status}.get)),
                  service=self.service, log=SimpleNamespace(warning=lambda *args: None))
        exec(compile(SCRIPT.read_text(encoding='utf-8'),str(SCRIPT),'exec'),ns)
        ns['datetime'] = SimpleNamespace(timezone=SimpleNamespace(utc=None),
                                         datetime=SimpleNamespace(now=lambda tz:SimpleNamespace(timestamp=lambda:NOW)))
        self.assertEqual([item[0] for item in triggers],['sensor.sil_auto2_status.updated'])
        self.publish = triggers[0][1]

    def test_only_optional_inputs_on_both_topics(self):
        for status in ('ready','held','live'):
            self.status.state = status
            self.calls.clear()
            self.publish()
            self.assertEqual([kwargs['topic'] for args,kwargs in self.calls],
                             ['SolarLimiterTest/Input/Auto2','SolarLimiter/Input/Auto2'])
            for args, kwargs in self.calls:
                self.assertEqual(args, ('mqtt','publish'))
                self.assertEqual((kwargs['qos'],kwargs['retain']), (0,False))
                self.assertEqual(json.loads(kwargs['payload']),
                                 dict(v=1,r=NOW,target=80,margin=5,b=[-22113,-30000,-30000],load=[900]*96))

    def test_reject_stale_future_unsafe_or_incomplete_attributes(self):
        for status in ('unavailable','waiting','error','blocked'):
            self.status.state = status
            self.publish()
        self.status.state='ready'
        for bad in (dict(updated=NOW-181),dict(updated=NOW+1),dict(target=0),dict(margin=21),
                    dict(load_profile=[900]*95),dict(load_profile=[True]*96),dict(load_profile=[12001]*96),
                    dict(bands=[{'offset':3.0001}]*3),dict(bands=[{'offset':None}]*3),dict(bands=[])):
            self.status.attributes = dict(self.attrs, **bad)
            self.publish()
        self.assertFalse(self.calls)

    def test_maximum_frame_and_one_unavailable_topic(self):
        self.attrs.update(updated=NOW-180, target=100, margin=20, load_profile=[12000]*96,
                          bands=[dict(offset=-3)]*3)
        def partial(*args, **kw):
            if kw['topic'].startswith('SolarLimiterTest/'):
                raise OSError()
            self.calls.append(kw)
        self.service.call = partial
        self.publish()
        self.assertEqual(len(self.calls),1)
        payload = self.calls[0]['payload']
        self.assertLessEqual(len(payload.encode()),768)
        self.assertEqual(json.loads(payload)['r'], NOW-180)


if __name__ == '__main__':
    unittest.main()
