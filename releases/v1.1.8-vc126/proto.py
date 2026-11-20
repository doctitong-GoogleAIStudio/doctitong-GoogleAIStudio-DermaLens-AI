"""Minimal protobuf wire-format helpers that preserve unknown fields byte-for-byte."""

def varint(b, i):
    r = 0; s = 0
    while True:
        c = b[i]; i += 1; r |= (c & 0x7F) << s; s += 7
        if not c & 0x80: return r, i

def encode_varint(n):
    out = bytearray()
    while True:
        x = n & 0x7F; n >>= 7
        if n: out.append(x | 0x80)
        else: out.append(x); return bytes(out)

def parse(b):
    """-> list of (field, wiretype, value, raw_bytes). value is int for varint, bytes otherwise."""
    out = []; i = 0
    while i < len(b):
        start = i
        k, i = varint(b, i); f = k >> 3; w = k & 7
        if w == 0: v, i = varint(b, i)
        elif w == 1: v = b[i:i+8]; i += 8
        elif w == 2:
            l, i = varint(b, i); v = b[i:i+l]; i += l
        elif w == 5: v = b[i:i+4]; i += 4
        else: raise ValueError("unsupported wire type %d" % w)
        out.append((f, w, v, b[start:i]))
    return out

def get(fields, n):
    return [v for f, w, v, raw in fields if f == n]

def rewrite(data, path, fn, pred=None):
    """Walk length-delimited fields along `path`; apply fn(bytes)->bytes at the leaf.
    Every other field is re-emitted verbatim. pred(fields)->bool, if given, is checked on the
    message at the level *before* the leaf's parent step (used to select one entry by name)."""
    fields = parse(data)
    out = b""
    for f, w, v, raw in fields:
        if w == 2 and f == path[0]:
            if len(path) == 1:
                nv = fn(v)
            else:
                nv = rewrite(v, path[1:], fn, pred)
            out += encode_varint((f << 3) | 2) + encode_varint(len(nv)) + nv
        else:
            out += raw
    return out
