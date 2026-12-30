"""Reviewed single-plate jobs. No automatic queue advancement."""
from contextlib import closing
import csv
import fcntl
import hashlib
import io
import math
from pathlib import Path
import re
import secrets
import time
import xml.etree.ElementTree as ET
import zipfile

from device import Card, MQTT, discover
from settings import STATE, Blocked, load_config, require, update_config


def check_settings(gcode, config):
    def header(name):
        values = re.findall(rb'^; ' + name + rb' = ([^\r\n]+)', gcode, re.M)
        require(len(values) == 1, f'Expected one {name.decode()} header.')
        return values[0].decode('utf-8')

    require(header(b'printer_settings_id') == 'Bambu Lab P1P 0.4 nozzle', 'Wrong printer or nozzle.')
    presets = next(csv.reader([header(b'filament_settings_id')], delimiter=';', strict=True))
    require(presets and all(p == config['preset'] for p in presets), 'Unexpected PLA preset.')
    require(set(header(b'filament_type').split(';')) == {'PLA'}, 'Expected PLA only.')

    first, later = config['first_layer'], config['other_layers']
    commands = re.findall(rb'^[ \t]*(M(?:140|190)\b[^;\r\n]*)', gcode, re.M | re.I)
    actual = [b' '.join(cmd.split()).decode('ascii') for cmd in commands]
    expected = [f'M140 S{first}', f'M190 S{first}', f'M140 S{later}', 'M140 S0']
    # Some profiles omit the layer change when both temperatures are equal.
    require(actual == expected or (first == later and actual == expected[:2] + expected[-1:]),
            'Bed commands do not match the configured first and later layer temperatures.')


def register(key, path):
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,47}', key),
            'Use a short job name with letters, digits, hyphens or underscores.')
    path = Path(path).expanduser().resolve(strict=True)
    require(path.is_file() and path.name.lower().endswith('.gcode.3mf'),
            'Export one sliced plate as a .gcode.3mf file.')
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with update_config() as config:
        require(config, 'Run p1p setup first.')
        jobs = config['jobs']
        require(key not in jobs, 'Name already registered. Choose another name for a new revision.')
        jobs[key] = dict(path=str(path), sha256=digest, name=f'{key}-{digest[:12]}.gcode.3mf')
        # Validation failure rolls back the new entry.
        return Job(key, config)


class Job:
    def __init__(self, key, config=None):
        if config is None:
            config = load_config()
        require(key in config['jobs'], 'Unknown plate. Run p1p list.')
        item = config['jobs'][key]
        source = Path(item['path']).expanduser()
        require(source.is_absolute(), 'Expected an absolute plate path.')
        self.key = key
        self.name = item['name']
        require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*\.gcode\.3mf', self.name),
                'Invalid SD card filename.')
        self.title = self.name.removesuffix('.gcode.3mf').replace('-', ' ')
        self.raw = source.read_bytes()
        require(hashlib.sha256(self.raw).hexdigest() == item['sha256'], 'Plate changed since review.')
        try:
            self._inspect(config)
        except (zipfile.BadZipFile, ET.ParseError, csv.Error, KeyError, TypeError, ValueError,
                AttributeError, RuntimeError, EOFError) as exc:
            raise Blocked('Invalid sliced plate or missing metadata.') from exc

    def _inspect(self, config):
        with zipfile.ZipFile(io.BytesIO(self.raw)) as z:
            paths = [n for n in z.namelist() if n.lower().endswith('.gcode')]
            require(len(paths) == 1 and re.fullmatch(r'Metadata/plate_[1-9][0-9]*\.gcode', paths[0]),
                    'Expected exactly one Bambu Studio plate toolpath.')
            self.param = paths[0]
            check_settings(z.read(self.param), config)
            plates = ET.fromstring(z.read('Metadata/slice_info.config')).findall('plate')
            require(len(plates) == 1, 'Expected one set of plate metadata.')
            info = plates[0]
        attrs = {m.get('key'): m.get('value') for m in info.findall('metadata')}
        require(attrs['outside']=='false' and attrs['nozzle_diameters']=='0.4', 'Invalid plate geometry.')
        self.seconds, self.grams = int(attrs['prediction']), float(attrs['weight'])
        self.materials = [(int(f.get('id')), f.get('color')[1:].upper(), float(f.get('used_g')))
                          for f in info.findall('filament') if f.get('type')=='PLA']
        require(self.materials and len(self.materials)==len(info.findall('filament')), 'Unexpected material.')
        require(self.seconds > 0 and math.isfinite(self.grams) and self.grams > 0 and
                all(1 <= i <= 16 and re.fullmatch('[0-9A-F]{6}', color) and math.isfinite(g) and g > 0
                    for i, color, g in self.materials) and
                len({i for i, _, _ in self.materials}) == len(self.materials), 'Invalid plate estimates or filaments.')

    def mapping(self, p):
        ams = p['ams']
        # Bambu Studio reads Auto Refill from home_flag bit 10. Each
        # filam_bak mask identifies a group of global AMS slot numbers.
        flags = p.get('home_flag')
        groups = p.get('filam_bak')
        if not (isinstance(flags, int) and flags & (1 << 10) and isinstance(groups, list)):
            groups = []
        mapping = [-1]*max(i for i,_,_ in self.materials)
        for i, color, grams in self.materials:
            matches = {}
            for a in ams['ams']:
                for t in a['tray']:
                    slot = int(a['id'])*4+int(t['id'])
                    if not (0 <= slot < 16 and int(ams['tray_exist_bits'],16) & (1<<slot)):
                        continue
                    if t.get('tray_color','')[:6].upper()!=color or t.get('tray_info_idx')!='GFA00' or t.get('tray_type')!='PLA':
                        continue
                    remaining = float(t.get('tray_weight',0) or 0)*float(t.get('remain',-1) or 0)/100
                    if remaining > 0:
                        matches[slot] = remaining
            eligible = {slot for slot, weight in matches.items() if weight >= grams + 10}
            for mask in groups:
                if type(mask) is not int or not 0 < mask < (1 << 16):
                    continue
                slots = [slot for slot in range(16) if mask & (1 << slot)]
                # Never count an absent, mismatched or unmeasured backup.
                if all(s in matches for s in slots) and sum(matches[s] for s in slots) >= grams + 10:
                    eligible.update(slots)
            require(eligible, f'Need PLA Basic #{color}, {grams:.1f} g plus 10 g reserve in one slot or a confirmed refill group. Check AMS estimate.')
            mapping[i-1] = min(eligible, key=lambda slot: (matches[slot], slot))
        return mapping

    def preflight(self, p):
        require(p['gcode_state'] in ('FINISH','IDLE'), 'Printer is busy or requires attention.')
        require(p.get('sdcard') is True and p.get('nozzle_diameter')=='0.4','Check SD card and nozzle.')
        require(p.get('print_error')==0 and p.get('hms')==[] and not p.get('force_upgrade'),
                'Resolve the printer alert first.')
        require(p.get('bed_target_temper')==p.get('nozzle_target_temper')==0, 'Heaters still active.')
        require(p.get('queue_total')==0 and p.get('ams_status')==0 and p['ams'].get('tray_now')=='255'
                and p['ams'].get('tray_reading_bits')=='0', 'Queue or AMS not idle.')
        return self.mapping(p)

    def start(self):
        STATE.mkdir(mode=0o700,parents=True,exist_ok=True)
        with (STATE/'start.lock').open('a+') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            ip,mode = discover()
            require(mode=='lan', 'Switch the P1P to LAN Only and Developer Mode.')
            with closing(MQTT(ip)) as client:
                mapping = self.preflight(client.status())
            print(f'Checking {self.title}, AMS map {mapping}. Verifying SD card copy.', flush=True)
            with closing(Card(ip)) as card:
                card.stage(self.name,self.raw)
            with closing(MQTT(ip)) as client:
                require(mapping==self.preflight(client.status()), 'AMS changed. Check spools.')
                client.request({'print':dict(sequence_id=str(secrets.randbelow(8999)+1000),
                    command='project_file',param=self.param,project_id='0',profile_id='0',
                    task_id='0',subtask_id='0',subtask_name=self.title,url='ftp:///'+self.name,
                    bed_type='auto',bed_leveling=True,flow_cali=False,vibration_cali=True,
                    layer_inspect=False,use_ams=True,ams_mapping=mapping,timelapse=False)})
                for p in client.reports(15):
                    if p.get('command')=='project_file' and p.get('subtask_name',self.title)==self.title:
                        require(p.get('result')=='success' and not p.get('err_code'),
                                f"Printer rejected start ({p.get('err_code','check display')}).")
                        break
            for _ in range(6):
                time.sleep(4)
                with closing(MQTT(ip)) as client:
                    p=client.status()
                if p.get('subtask_name')==self.title and p['gcode_state'] in ('RUNNING','PREPARE'):
                    print(self.title, p['gcode_state'])
                    return
            raise Blocked('Start not confirmed. Check status before doing anything else.')
