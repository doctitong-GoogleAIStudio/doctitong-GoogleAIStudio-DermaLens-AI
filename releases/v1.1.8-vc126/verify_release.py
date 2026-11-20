"""Verify the patched + re-signed v1.1.8 vc126 outputs against the originals."""
import hashlib, base64, re, subprocess, zipfile, json, os
from proto import parse, get
import jarsign

D = r"C:\Users\User\Desktop\EMERGENT DEPLOYMENT\DermaLens AI"
NEW_AAB = os.path.join(D, "AI Dermatologist v1.1.8 vc126.aab")
NEW_APK = os.path.join(D, "AI Dermatologist v1.1.8 vc126.apk")
OLD_AAB = os.path.join(D, "DermaLens AI v1.1.8-vc124.aab")
OLD_APK = os.path.join(D, "DermaLens AI v1.1.8.apk")

def sha(b): return hashlib.sha256(b).hexdigest()

# ---------------- AAB
z = zipfile.ZipFile(NEW_AAB); zo = zipfile.ZipFile(OLD_AAB)
print("== AAB ==")
print("zip testzip:", z.testzip())
names = [n for n in z.namelist() if not jarsign.is_sig(n)]
onames = [n for n in zo.namelist() if not jarsign.is_sig(n)]
print("same entry set:", set(names) == set(onames), "| order preserved:", names == onames)
changed = [n for n in names if sha(z.read(n)) != sha(zo.read(n))]
print("entries that differ from original:", changed)
# manifest
out = []
from aabdump import dump
dump(z.read("base/manifest/AndroidManifest.xml"), 0, out)
print("manifest:", re.search(r'<manifest [^>]*versionCode="[^"]*" [^>]*versionName="[^"]*"', out[0]).group(0)[:120], "...")
# app_name
r = z.read("base/resources.pb")
for pkg in get(parse(r), 2):
    for t in get(parse(pkg), 3):
        tf = parse(t)
        if get(tf, 2)[0] == b"string":
            for e in get(tf, 3):
                ef = parse(e)
                if get(ef, 2)[0] == b"app_name":
                    for cv in get(ef, 6):
                        item = get(parse(get(parse(cv), 2)[0]), 4)[0]
                        print("app_name =", get(parse(get(parse(item), 2)[0]), 1)[0].decode())
cfg = json.loads(z.read("base/assets/app.config")); print("app.config name/versionCode:", cfg["name"], cfg["android"]["versionCode"])
# signature integrity
mf = z.read("META-INF/MANIFEST.MF"); sf = z.read("META-INF/AIDERMAT.SF")
def sections(t):
    t = t.replace(b"\r\n ", b"").replace(b"\r\n", b"\n")
    return [s for s in t.split(b"\n\n") if s.startswith(b"Name:")]
bad = 0; n = 0
for s in sections(mf):
    name = re.search(rb"Name: (.*)", s).group(1).decode(); dig = re.search(rb"SHA-256-Digest: (.*)", s).group(1).decode()
    n += 1
    if base64.b64encode(hashlib.sha256(z.read(name)).digest()).decode() != dig: bad += 1
print(f"MANIFEST.MF entries {n} (zip non-sig entries {len(names)}), digest mismatches: {bad}")
print("SF manifest digest ok:", base64.b64encode(hashlib.sha256(mf).digest()).decode().encode() in sf)
open("_v.sf", "wb").write(sf); open("_v.rsa", "wb").write(z.read("META-INF/AIDERMAT.RSA"))
r = subprocess.run(["openssl", "cms", "-verify", "-inform", "DER", "-in", "_v.rsa", "-content", "_v.sf", "-noverify", "-out", "NUL"], capture_output=True, text=True)
print("CMS signature over .SF:", r.stderr.strip())
r = subprocess.run(["openssl", "pkcs7", "-inform", "DER", "-in", "_v.rsa", "-print_certs", "-noout", "-text"], capture_output=True, text=True)
os.remove("_v.sf"); os.remove("_v.rsa")
print("signer:", re.search(r"Subject: (.*)", r.stdout).group(1))
print("zip order: first entries =", z.namelist()[:3])

# ---------------- APK
print("\n== APK ==")
a = zipfile.ZipFile(NEW_APK); ao = zipfile.ZipFile(OLD_APK)
an = [x for x in a.namelist() if not jarsign.is_sig(x)]; aon = [x for x in ao.namelist() if not jarsign.is_sig(x)]
print("same entry set:", set(an) == set(aon))
print("entries that differ from original:", [x for x in an if sha(a.read(x)) != sha(ao.read(x))])
cfg = json.loads(a.read("assets/app.config")); print("app.config name/versionCode:", cfg["name"], cfg["android"]["versionCode"])
BT = os.path.join(os.environ["LOCALAPPDATA"], "Android", "Sdk", "build-tools", "36.1.0")
r = subprocess.run([os.path.join(BT, "aapt2.exe"), "dump", "badging", NEW_APK], capture_output=True, text=True, errors="replace")
for l in r.stdout.splitlines():
    if l.startswith(("package:", "application-label:", "sdkVersion", "targetSdkVersion", "native-code")): print(l)
r = subprocess.run([os.path.join(BT, "zipalign.exe"), "-c", "-P", "16", "4", NEW_APK], capture_output=True, text=True)
print("zipalign -P 16 check:", "OK" if r.returncode == 0 else r.stdout[-300:])
stored_so = [i for i in a.infolist() if i.filename.endswith(".so")]
print("native libs stored uncompressed:", all(i.compress_type == 0 for i in stored_so), f"({len(stored_so)} libs)")
