"""Tiny OSC client for a Behringer X Air (XR18) mixer."""
import socket, struct, time

MIXER = ("192.168.0.192", 10024)
_s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
_s.settimeout(0.5)


def _pad(b):
    return b + b"\0" * ((4 - len(b) % 4) % 4)


def _msg(addr, *args):
    tags = ","
    body = b""
    for a in args:
        if isinstance(a, float):
            tags += "f"; body += struct.pack(">f", a)
        elif isinstance(a, int):
            tags += "i"; body += struct.pack(">i", a)
        else:
            tags += "s"; body += _pad(str(a).encode() + b"\0")
    return _pad(addr.encode() + b"\0") + _pad(tags.encode() + b"\0") + body


def _parse(data):
    i = data.index(b"\0"); addr = data[:i].decode(); i = (i + 4) & ~3
    j = data.index(b"\0", i); tags = data[i + 1:j].decode(); i = (j + 4) & ~3
    out = []
    for t in tags:
        if t == "f":
            out.append(struct.unpack(">f", data[i:i + 4])[0]); i += 4
        elif t == "i":
            out.append(struct.unpack(">i", data[i:i + 4])[0]); i += 4
        elif t == "s":
            j = data.index(b"\0", i); out.append(data[i:j].decode(errors="replace")); i = (j + 4) & ~3
        elif t == "b":
            n = struct.unpack(">i", data[i:i + 4])[0]; out.append(data[i + 4:i + 4 + n]); i += 4 + ((n + 3) & ~3)
    return addr, out


def _drain():
    _s.settimeout(0.01)
    try:
        while True:
            _s.recvfrom(65536)
    except socket.timeout:
        pass
    _s.settimeout(0.5)


def get(addr):
    _drain()
    _s.sendto(_msg(addr), MIXER)
    try:
        data, _ = _s.recvfrom(65536)
    except socket.timeout:
        return None
    a, out = _parse(data)
    return out[0] if len(out) == 1 else out


def set(addr, value):
    _s.sendto(_msg(addr, value), MIXER)
    time.sleep(0.02)


def node(path):
    """Text dump of a parameter group, e.g. node('ch/01/mix')."""
    _drain()
    _s.sendto(_msg("/node", path), MIXER)
    try:
        data, _ = _s.recvfrom(65536)
    except socket.timeout:
        return None
    return _parse(data)[1][0].strip()
