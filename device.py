"""P1P LAN transport. TLS trust and pairing come from the installed Bambu Studio."""
import contextlib
import ftplib
import ipaddress
import json
import secrets
import select
import socket
import ssl
import time

from settings import Blocked, CA, pairing, require


def discover(seconds=17):
    """Listen for the paired P1P only. Never send credentials based on a broadcast."""
    serial, _ = pairing()
    with contextlib.ExitStack() as stack:
        readers = []
        for port in (1990, 2021):
            s = stack.enter_context(socket.socket(socket.AF_INET, socket.SOCK_DGRAM))
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind(('', port))
                s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                             socket.inet_aton('239.255.255.250') + socket.inet_aton('0.0.0.0'))
            except OSError:
                continue
            readers.append(s)
        require(readers, 'Printer discovery unavailable.')
        deadline = time.monotonic() + seconds
        while (left := deadline - time.monotonic()) > 0:
            for s in select.select(readers, [], [], left)[0]:
                packet, (ip, _) = s.recvfrom(8192)
                if serial.encode() not in packet or not ipaddress.ip_address(ip).is_private:
                    continue
                fields = {k.lower().split('.')[0]: v.strip() for line in packet.decode(errors='replace').splitlines()
                          for k, sep, v in [line.partition(':')] if sep}
                if fields.get('devmodel') == 'C11':
                    return ip, fields.get('devconnect', 'unknown').lower()
    raise Blocked('No P1P broadcast yet. Check printer Wi-Fi and LAN settings.')


def field(s):
    data = s.encode()
    return len(data).to_bytes(2, 'big') + data


class MQTT:
    def __init__(self, ip):
        self.serial, code = pairing()
        ctx = ssl.create_default_context(cafile=CA)
        self.sock = ctx.wrap_socket(socket.create_connection((ip, 8883), timeout=8),
                                    server_hostname=self.serial)
        self.topic = 'device/' + self.serial + '/'
        try:
            self.send(16, field('MQTT') + bytes([4,194,0,60]) + field('local_' + secrets.token_hex(5))
                      + field('bblp') + field(code))
            require(self.recv() == (32, b'\x00\x00'), 'Pairing declined. Re-pair in Bambu Studio.')
            self.send(130, b'\x00\x01' + field(self.topic+'report') + b'\x00')
            require(self.recv() == (144, b'\x00\x01\x00'), 'Status subscription declined.')
        except Exception:
            self.close()
            raise

    def close(self):
        with contextlib.suppress(OSError):
            self.send(224,b'')
        self.sock.close()

    def send(self, header, data):
        size = len(data)
        prefix = bytearray([header])
        while size >= 128:
            prefix.append(size % 128 + 128)
            size //= 128
        prefix.append(size)
        self.sock.sendall(prefix + data)

    def read(self, n):
        buf = bytearray()
        while len(buf) < n:
            part = self.sock.recv(n - len(buf))
            require(part, 'Printer closed the connection.')
            buf.extend(part)
        return bytes(buf)

    def recv(self):
        header = self.read(1)[0]
        length = 0
        for i in range(4):
            n = self.read(1)[0]
            length += (n & 127) << (7*i)
            if n < 128:
                require(length < 1000000, 'Oversized report.')
                return header, self.read(length)
        raise Blocked('Malformed report.')

    def request(self, payload):
        self.send(48, field(self.topic+'request') + json.dumps(payload).encode())

    def reports(self, seconds):
        prefix = field(self.topic+'report')
        deadline = time.monotonic() + seconds
        while (left := deadline - time.monotonic()) > 0:
            self.sock.settimeout(left)
            try:
                typ, data = self.recv()
            except TimeoutError:
                break
            if typ == 48 and data.startswith(prefix):
                yield json.loads(data[len(prefix):]).get('print', {})

    def status(self):
        self.request({'pushing': {'sequence_id':'0','command':'pushall'}})
        for p in self.reports(12):
            if all(k in p for k in ('gcode_state','nozzle_temper','bed_temper','hms','ams')):
                return p
        raise Blocked('No full status report from the printer.')


class Card(ftplib.FTP_TLS):
    def __init__(self, ip):
        serial, code = pairing()
        super().__init__(context=ssl.create_default_context(cafile=CA), timeout=40)
        self.host = serial
        self.sock = self.context.wrap_socket(socket.create_connection((ip,990),timeout=40),
                                             server_hostname=serial)
        self.af = self.sock.family
        self.file = self.sock.makefile('r',encoding=self.encoding)
        self.welcome = self.getresp()
        self.login('bblp', code)
        self.prot_p()

    def ntransfercmd(self, cmd, rest=None):
        sock, n = ftplib.FTP.ntransfercmd(self, cmd, rest)
        return self.context.wrap_socket(sock, server_hostname=self.host, session=self.sock.session), n

    def verify(self, name, raw):
        self.voidcmd('TYPE I')
        require(self.size(name) == len(raw), 'SD card file size mismatch.')
        with self.transfercmd('RETR ' + name) as sock:
            offset = 0
            while data := sock.recv(32768):
                require(data == raw[offset:offset+len(data)], 'SD card verification failed.')
                offset += len(data)
        self.voidresp()
        require(offset == len(raw), 'Short SD card read.')

    def stage(self, name, raw):
        listing = {n.split('/')[-1].lower() for n in self.nlst()}
        if name.lower() not in listing:
            tmp = 'p1p-' + secrets.token_hex(6) + '.part'
            self.voidcmd('TYPE I')
            with self.transfercmd('STOR ' + tmp) as sock:
                for i in range(0,len(raw),16384):
                    sock.sendall(raw[i:i+16384])
                sock.settimeout(3)
                with contextlib.suppress(OSError):
                    sock.unwrap()
            self.voidresp()
            self.rename(tmp,name)
        self.verify(name, raw)
