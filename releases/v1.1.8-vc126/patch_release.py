"""DermaLens AI v1.1.8 -> "AI Dermatologist v1.1.8 vc126"

Rewrites the Emergent v1.1.8 archives so that
  * the launcher label (string resource app_name) becomes "AI Dermatologist v1.1.8 vc126"
  * android:versionCode becomes 126 (versionName 1.1.8 unchanged)
  * the 15 launcher-icon mipmaps + 5 splash-screen logos are replaced with the new
    "AI Dermatologist" artwork (gen_icons.py)
  * assets/app.config (expo-constants manifest): name "AI Dermatologist" (About screen), versionCode 126
Every other entry is byte-identical to the Emergent build (compression method kept).

  AAB: base/manifest/AndroidManifest.xml (aapt2 proto XML), base/resources.pb (proto resource
       table, nested length prefixes re-encoded), base/assets/app.config; then JAR-signed
       (MANIFEST.MF / .SF / .RSA, SHA-256withRSA) with the Play upload key.
  APK: AndroidManifest.xml (binary XML), resources.arsc (global UTF-8 string pool rebuilt),
       assets/app.config; unsigned output is then zipaligned (-P 16) and apksigner-signed.
"""
import json, os, struct, sys, zipfile
from proto import parse, get, rewrite, encode_varint
import jarsign
import gen_icons

OLD_NAME = "DermaLens AI v1.1.8"
NEW_NAME = "AI Dermatologist v1.1.8 vc126"      # launcher label (string resource app_name)
CFG_NAME = "AI Dermatologist"                   # expo-constants name -> shown on the About screen (version is shown separately)
OLD_VC, NEW_VC = 124, 126

SRC_DIR = r"C:\Users\User\Desktop\EMERGENT DEPLOYMENT\DermaLens AI"
IN_AAB = os.path.join(SRC_DIR, "DermaLens AI v1.1.8-vc124.aab")
IN_APK = os.path.join(SRC_DIR, "DermaLens AI v1.1.8.apk")
OUT_AAB = os.path.join(SRC_DIR, "AI Dermatologist v1.1.8 vc126.aab")
OUT_APK_UNSIGNED = "AI Dermatologist v1.1.8 vc126-unsigned.apk"

# ----------------------------------------------------------------------------- AAB patches
def patch_proto_manifest(data):
    """versionCode XmlAttribute carries the value twice: string (tag 0x1a) + compiled int (tag 0x30)."""
    k = data.find(b"versionCode"); assert k > 0
    seg = data[k:k + 80]
    old_s, new_s = str(OLD_VC).encode(), str(NEW_VC).encode()
    sp = b"\x1a" + bytes([len(old_s)]) + old_s
    ip = b"\x30" + encode_varint(OLD_VC)
    assert seg.count(sp) == 1 and seg.count(ip) == 1, "versionCode attribute not where expected"
    seg = seg.replace(sp, b"\x1a" + bytes([len(new_s)]) + new_s).replace(ip, b"\x30" + encode_varint(NEW_VC))
    assert len(seg) == 80
    return data[:k] + seg + data[k + 80:]

def patch_resources_pb(data):
    hits = []
    def leaf(v):
        if v == OLD_NAME.encode():
            hits.append(v); return NEW_NAME.encode()
        return v
    # ResourceTable.package -> Package.type -> Type.entry -> Entry.config_value -> ConfigValue.value
    #   -> Value.item -> Item.str -> String.value
    out = rewrite(data, [2, 3, 3, 6, 2, 4, 2, 1], leaf)
    assert len(hits) == 1, f"expected exactly one app_name string, replaced {len(hits)}"
    return out

def patch_app_config(data):
    cfg = json.loads(data.decode("utf-8"))
    assert cfg["name"] == OLD_NAME  # APK app.config still carries Emergent's own counter (118), so versionCode is not asserted
    cfg["name"] = CFG_NAME
    cfg["android"]["versionCode"] = NEW_VC
    return json.dumps(cfg, separators=(",", ":")).encode("utf-8")

# ----------------------------------------------------------------------------- APK patches
def patch_binary_manifest(data):
    pat = struct.pack("<HBBI", 8, 0, 0x10, OLD_VC)
    assert data.count(pat) == 1, "expected exactly one TYPE_INT_DEC attribute == old versionCode"
    return data.replace(pat, struct.pack("<HBBI", 8, 0, 0x10, NEW_VC))

def _utf8_len(b, i):
    n = b[i]; i += 1
    if n & 0x80: n = ((n & 0x7F) << 8) | b[i]; i += 1
    return n, i

def _enc_len(n):
    return bytes([n]) if n < 0x80 else bytes([0x80 | (n >> 8), n & 0xFF])

def patch_arsc(data):
    """Rebuild the global string pool (UTF-8) with one string replaced; package chunks untouched."""
    t, hs, total = struct.unpack_from("<HHI", data, 0)
    assert t == 0x0002 and total == len(data)
    p = hs  # first chunk after the table header = global string pool
    pt, phs, psz = struct.unpack_from("<HHI", data, p)
    assert pt == 0x0001 and phs == 28
    count, style_count, flags, strings_start, styles_start = struct.unpack_from("<IIIII", data, p + 8)
    assert flags & 0x100, "only UTF-8 pools handled"
    assert style_count == 0, "styled strings not handled"
    offs = struct.unpack_from("<%dI" % count, data, p + 28)
    base = p + strings_start
    raw = []  # raw encoded string records, kept verbatim except the one we change
    replaced = 0
    for o in offs:
        i = base + o
        u16n, j = _utf8_len(data, i)
        u8n, j = _utf8_len(data, j)
        rec = data[i:j + u8n + 1]
        assert data[j + u8n] == 0
        if data[j:j + u8n] == OLD_NAME.encode():
            nb = NEW_NAME.encode()
            rec = _enc_len(len(NEW_NAME)) + _enc_len(len(nb)) + nb + b"\x00"
            replaced += 1
        raw.append(rec)
    assert replaced == 1, f"replaced {replaced} strings, expected 1"
    new_offs = []; body = b""
    for rec in raw:
        new_offs.append(len(body)); body += rec
    while len(body) % 4: body += b"\x00"
    pool = struct.pack("<HHIIIIII", 0x0001, 28, 28 + 4 * count + len(body), count, 0, flags, 28 + 4 * count, 0)
    pool += struct.pack("<%dI" % count, *new_offs) + body
    rest = data[p + psz:]
    out = data[:p] + pool + rest
    out = struct.pack("<HHI", 0x0002, hs, len(out)) + out[8:]
    return out

# ----------------------------------------------------------------------------- zip rewrite
def rewrite_zip(src, dst, patches, drop_sig=False):
    zin = zipfile.ZipFile(src)
    if os.path.exists(dst): os.remove(dst)
    zout = zipfile.ZipFile(dst, "w")
    seen = set()
    for info in zin.infolist():
        if drop_sig and jarsign.is_sig(info.filename): continue
        d = zin.read(info.filename)
        if info.filename in patches:
            d = patches[info.filename](d); seen.add(info.filename)
        zi = zipfile.ZipInfo(info.filename, date_time=info.date_time)
        zi.compress_type = info.compress_type; zi.external_attr = info.external_attr; zi.create_system = info.create_system
        zout.writestr(zi, d)
    zout.close(); zin.close()
    missing = set(patches) - seen
    assert not missing, f"entries not found: {missing}"
    print("wrote", dst)

def image_patches():
    """{aab_entry: fn} and {apk_entry: fn}. APK resource names are obfuscated (res/xx.webp), so the
    APK entries are found by matching (size, crc) of the original AAB entries."""
    images = gen_icons.generate()
    aab = {name: (lambda d, b=data: b) for name, data in images.items()}
    zin = zipfile.ZipFile(IN_AAB)
    sig = {(i.file_size, i.CRC): i.filename for i in zin.infolist() if i.filename in images}
    zin.close()
    zin = zipfile.ZipFile(IN_APK)
    apk = {i.filename: aab[sig[(i.file_size, i.CRC)]] for i in zin.infolist()
           if i.filename.startswith("res/") and (i.file_size, i.CRC) in sig}
    zin.close()
    assert len(sig) == len(images) == len(apk) == 20, (len(sig), len(images), len(apk))
    return aab, apk

if __name__ == "__main__":
    aab_images, apk_images = image_patches()
    aab_patches = {
        "base/manifest/AndroidManifest.xml": patch_proto_manifest,
        "base/resources.pb": patch_resources_pb,
        "base/assets/app.config": patch_app_config,
        **aab_images,
    }
    apk_patches = {
        "AndroidManifest.xml": patch_binary_manifest,
        "resources.arsc": patch_arsc,
        "assets/app.config": patch_app_config,
        **apk_images,
    }
    # AAB: patch + JAR-sign in one pass (old signature entries dropped)
    jarsign.sign_bundle(IN_AAB, OUT_AAB, aab_patches, "signer-cert.pem", "signer-key.pem", "pw.txt", signer="AIDERMAT")
    print("wrote", OUT_AAB)
    # APK: unsigned output; zipalign + apksigner run afterwards
    rewrite_zip(IN_APK, OUT_APK_UNSIGNED, apk_patches)
