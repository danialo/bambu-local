"""Per-user configuration. The printer access code stays in Bambu Studio."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile


def location(variable, default):
    return Path(os.environ.get(variable) or default).expanduser()


HOME = Path.home()
CONFIG = location('XDG_CONFIG_HOME', HOME / '.config') / 'p1p-local' / 'plates.json'
STATE = location('XDG_STATE_HOME', HOME / '.local/state') / 'p1p-local'
STUDIO = location('P1P_STUDIO_CONFIG', HOME / '.var/app/com.bambulab.BambuStudio/config/BambuStudio/BambuStudio.conf')
CERT = Path('app/com.bambulab.BambuStudio/current/active/files/share/BambuStudio/cert/printer.cer')
USER_CA = location('XDG_DATA_HOME', HOME / '.local/share') / 'flatpak' / CERT
CA = location('P1P_CA', USER_CA if USER_CA.is_file() else Path('/var/lib/flatpak') / CERT)


class Blocked(Exception):
    pass


def require(ok, message):
    if not ok:
        raise Blocked(message)


def validate(data):
    require(isinstance(data, dict) and isinstance(data.get('jobs'), dict)
            and re.fullmatch('[a-f0-9]{64}', str(data.get('device', ''))),
            'Invalid printer configuration.')
    preset = data.get('preset')
    require(isinstance(preset, str) and preset.strip() and preset.isprintable(),
            'Supply the exact name of your PLA preset.')
    for field in ('first_layer', 'other_layers'):
        value = data.get(field)
        require(type(value) is int and 0 < value <= 100, 'Expected bed temperature in whole degrees C (1–100).')
    return data


def load_config():
    require(CONFIG.is_file(), 'No local configuration. Run p1p setup --help first.')
    return validate(json.loads(CONFIG.read_text(encoding='utf-8')))


@contextmanager
def update_config():
    """Serialize local writers and publish only a fully validated manifest."""
    CONFIG.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    with CONFIG.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = load_config() if CONFIG.exists() else {}
        yield data
        payload = json.dumps(validate(data), indent=2) + '\n'
        temp = tempfile.NamedTemporaryFile('w', dir=CONFIG.parent, delete=False)
        tmp = Path(temp.name)
        try:
            with temp:
                temp.write(payload)
            tmp.replace(CONFIG)
        finally:
            tmp.unlink(missing_ok=True)


def paired_devices():
    require(STUDIO.is_file(), 'Bambu Studio configuration missing. Check P1P_STUDIO_CONFIG.')
    data = json.loads(STUDIO.read_text(encoding='utf-8'))
    require(isinstance(data, dict), 'Unexpected Bambu Studio configuration format.')
    codes = data.get('access_code')
    require(isinstance(codes, dict) and codes, 'Pair the printer in Bambu Studio first.')
    return codes


def device_id(serial):
    return hashlib.sha256(serial.encode()).hexdigest()


def setup(serial, preset, first_layer, other_layers):
    serial = serial.strip()
    require(serial and paired_devices().get(serial), 'No matching Bambu Studio pairing. Check the printer serial.')
    require(CA.is_file(), 'Printer certificate missing. Check P1P_CA.')
    with update_config() as config:
        require(not config, 'Local configuration already exists. Back it up before replacing it.')
        config.update(device=device_id(serial), preset=preset, first_layer=first_layer,
                      other_layers=other_layers, jobs={})


def pairing():
    expected = load_config()['device']
    for serial, code in paired_devices().items():
        if code and device_id(serial) == expected:
            return serial, code
    raise Blocked('Paired P1P missing from Bambu Studio.')
