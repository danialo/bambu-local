"""Offline checks. No network, motion or heat."""
from copy import deepcopy
import runpy
import unittest
from pathlib import Path
from unittest.mock import patch
import json
import os
import subprocess
import tempfile
import zipfile
from plates import Job, register
from settings import Blocked
import settings

alert=runpy.run_path(str(Path(__file__).with_name('p1p')))['alert']


def ready():
    return dict(gcode_state='FINISH',queue_total=0,print_error=0,hms=[],sdcard=True,
                nozzle_diameter='0.4',bed_target_temper=0,nozzle_target_temper=0,ams_status=0,
                ams={'tray_now':'255','tray_reading_bits':'0','tray_exist_bits':'f0',
                     'ams':[{'id':'1','tray':[
                         dict(id=str(n),tray_color=color+'FF',tray_info_idx='GFA00',tray_type='PLA',
                              tray_weight='1000',remain=85)
                         for n,color in enumerate(('FFFFFF','C12E1F','000000','FCE300'))]}]})


def fixture(path, colors=('000000',), plate=12, first=55, other=50, preset='My PLA'):
    # Incomplete synthetic data for the parser only. No real model or printable toolpath.
    gcode = (f'; printer_settings_id = Bambu Lab P1P 0.4 nozzle\n'
             f'; filament_settings_id = "{preset}"\n; filament_type = PLA\n'
             f'M140 S{first}\nM190 S{first}\nM140 S{other}\nM140 S0\n')
    filaments = ''.join(f'<filament id="{i}" type="PLA" color="#{color}" used_g="{198/len(colors)}"/>'
                        for i, color in enumerate(colors, 1))
    with zipfile.ZipFile(path, 'w') as z:
        z.writestr(f'Metadata/plate_{plate}.gcode', gcode)
        z.writestr('Metadata/slice_info.config', f"""<config><plate>
            <metadata key="outside" value="false"/><metadata key="nozzle_diameters" value="0.4"/>
            <metadata key="prediction" value="7200"/><metadata key="weight" value="198"/>
            {filaments}</plate></config>""")
    return path


class TestLocal(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.studio = self.root / 'studio.conf'
        self.studio.write_text(json.dumps({'access_code': {'demo-serial': 'dummy-code'}}))
        self.ca = self.root / 'printer.cer'
        self.ca.touch()
        self.manifest = self.root / 'p1p-local' / 'plates.json'
        mock_paths = patch.multiple(settings, STUDIO=self.studio, CA=self.ca, CONFIG=self.manifest)
        mock_paths.start()
        self.addCleanup(mock_paths.stop)
        settings.setup('demo-serial', 'My PLA', 55, 50)
        self.single = fixture(self.root/'Example with spaces.gcode.3mf')
        multi = fixture(self.root/'multicolor.gcode.3mf',
                        ('FFFFFF','C12E1F','000000','FCE300','FF6A13'), plate=1)
        self.jobs = {'sample': register('sample', self.single), 'multi': register('multi', multi)}

    def test_inventory(self):
        self.assertEqual(Job('sample').param, 'Metadata/plate_12.gcode')
        self.assertEqual(Job('sample').preflight(ready()), [6])
        self.assertRegex(Job('sample').name, r'^sample-[a-f0-9]{12}\.gcode\.3mf$')
        self.assertEqual(settings.pairing(), ('demo-serial','dummy-code'))
        self.assertEqual(self.manifest.stat().st_mode & 0o777, 0o600)
        for secret in ('demo-serial','dummy-code'):
            self.assertNotIn(secret, self.manifest.read_text())

    def test_no_implicit_replacement(self):
        original = self.manifest.read_bytes()
        with self.assertRaises(Blocked):
            register('sample', self.single)
        with self.assertRaises(Blocked):
            settings.setup('demo-serial','Other PLA',60,55)
        self.assertEqual(self.manifest.read_bytes(), original)

    def test_wrong_profile_or_temperature(self):
        for changes in (dict(first=65), dict(other=55), dict(preset='Other PLA')):
            wrong = fixture(self.root/'other.gcode.3mf', **changes)
            with self.subTest(changes=changes), self.assertRaises(Blocked):
                register('other', wrong)
            self.assertNotIn('other', settings.load_config()['jobs'])

    def test_multiple_plates(self):
        other = fixture(self.root/'multi-plate.gcode.3mf')
        with zipfile.ZipFile(other, 'a') as z:
            z.writestr('Metadata/plate_2.gcode','')
        with self.assertRaises(Blocked):
            register('extra', other)

    def test_cli_offline(self):
        def cli(*args):
            return subprocess.run([str(Path(__file__).resolve().with_name('p1p')), *args],
                                  capture_output=True, text=True,
                                  env=dict(os.environ, HOME=str(self.root), XDG_CONFIG_HOME=str(self.root),
                                           P1P_STUDIO_CONFIG=str(self.studio), P1P_CA=str(self.ca)))
        self.assertEqual(cli('doctor').returncode, 0)
        self.assertIn('sample', cli('list').stdout)
        self.assertEqual(cli('start','sample').returncode, 2)
        self.assertEqual(cli('add','another',str(self.single)).returncode, 2)
        self.manifest.unlink()
        self.assertIn('setup',cli('list').stdout)
        self.assertIn('setup',cli('doctor').stdout)
        self.assertNotEqual(cli('check','sample').returncode,0)
        self.assertFalse(self.manifest.exists())

    def test_missing_orange(self):
        p=ready()
        with self.assertRaises(Blocked):
            self.jobs['multi'].preflight(p)
        second=deepcopy(p['ams']['ams'][0])
        second['id']='0'
        second['tray']=second['tray'][:1]
        second['tray'][0]['tray_color']='FF6A13FF'
        p['ams']['ams'].append(second)
        p['ams']['tray_exist_bits']='f1'
        self.assertEqual(self.jobs['multi'].preflight(p),[4,5,6,7,0])

    def test_busy_and_faults(self):
        for change in (dict(gcode_state='RUNNING'),dict(gcode_state='PAUSE'),dict(gcode_state='PREPARE'),
                       dict(hms=[1]),dict(print_error=1),dict(bed_target_temper=60),dict(sdcard=False),
                       dict(nozzle_diameter='0.6'),dict(ams_status=1),dict(queue_total=1)):
            with self.subTest(change=change), self.assertRaises(Blocked):
                self.jobs['sample'].preflight(ready()|change)

    def test_spool(self):
        for change in (dict(remain=5),dict(remain=-1),dict(tray_type='PETG'),dict(tray_color='00AE42FF')):
            p=ready()
            p['ams']['ams'][0]['tray'][2].update(change)
            with self.assertRaises(Blocked):
                self.jobs['sample'].preflight(p)

    def test_partial_spool_first(self):
        p=ready()
        trays=p['ams']['ams'][0]['tray']
        trays[0].update(tray_color='000000FF',remain=73)
        trays[2].update(remain=6)
        job=self.jobs['sample']
        self.assertEqual(job.preflight(p),[4])
        p.update(home_flag=1024,filam_bak=[80])
        self.assertEqual(job.preflight(p),[6])
        for change in (dict(home_flag=0),dict(filam_bak=[]),dict(filam_bak=[112]),
                       dict(filam_bak=[5]),dict(filam_bak=['80'])):
            self.assertEqual(job.preflight(p|change),[4])
        trays[0].update(remain=16)
        self.assertEqual(job.preflight(p),[6])
        trays[0].update(remain=14)
        with self.assertRaises(Blocked):
            job.preflight(p)
        trays[0].update(remain=73)
        trays[2].update(remain=40)
        self.assertEqual(job.preflight(p|dict(home_flag=0)),[6])
        trays[2].update(remain=-1)
        self.assertEqual(job.preflight(p),[4])

    def test_altered_file(self):
        self.single.write_bytes(b'changed')
        with self.assertRaises(Blocked):
            Job('sample')

    def test_monitor(self):
        p=ready()|dict(subtask_name='sample')
        active,_=alert(p|dict(gcode_state='RUNNING'),{})
        finished,msg=alert(p,active)
        self.assertIn('finished',msg)
        self.assertIsNone(alert(p,finished)[1])
        self.assertIn('attention',alert(p|dict(gcode_state='PAUSE'),active)[1])
        self.assertIn('attention',alert(p|dict(hms=[1]),active)[1])


if __name__=='__main__':
    unittest.main()
