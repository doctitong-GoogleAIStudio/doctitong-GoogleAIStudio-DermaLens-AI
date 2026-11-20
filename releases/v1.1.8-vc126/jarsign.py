import hashlib, base64, zipfile, subprocess, os, sys

CREATED_BY = "17.0.20.1 (Eclipse Adoptium)"

def is_sig(name):
    if not name.startswith("META-INF/"): return False
    b = name[9:]
    return b == "MANIFEST.MF" or b.upper().endswith((".SF", ".RSA", ".DSA", ".EC"))

def wrap72(line):
    """Java Manifest.make72Safe (JDK 17): 72 chars, then '\r\n ' + 71 chars per continuation line."""
    b = line.encode("utf-8")
    if len(b) <= 72: return b
    out = b[:72]; i = 72
    while i < len(b):
        out += b"\r\n " + b[i:i+71]; i += 71
    return out

def section(name, digest):
    return wrap72("Name: " + name) + b"\r\n" + wrap72("SHA-256-Digest: " + digest) + b"\r\n\r\n"

def b64sha(data): return base64.b64encode(hashlib.sha256(data).digest()).decode()

def build_manifest(entries):
    """entries: list of (name, bytes). Returns (manifest_bytes, main_bytes, {name: section_bytes})"""
    main = b"Manifest-Version: 1.0\r\nCreated-By: " + CREATED_BY.encode() + b"\r\n\r\n"
    secs = {}
    body = b""
    for name, data in entries:
        s = section(name, b64sha(data)); secs[name] = s; body += s
    return main + body, main, secs

def build_sf(manifest, main, secs):
    sf = (b"Signature-Version: 1.0\r\n"
          b"SHA-256-Digest-Manifest-Main-Attributes: " + b64sha(main).encode() + b"\r\n"
          b"SHA-256-Digest-Manifest: " + b64sha(manifest).encode() + b"\r\n"
          b"Created-By: " + CREATED_BY.encode() + b"\r\n\r\n")
    for name, s in secs.items():
        sf += section(name, b64sha(s))
    return sf

def sign_sf(sf_bytes, cert, key, pwfile, out_rsa):
    open("_tmp.sf", "wb").write(sf_bytes)
    subprocess.check_call(["openssl", "cms", "-sign", "-binary", "-nosmimecap", "-outform", "DER", "-md", "sha256",
                           "-in", "_tmp.sf", "-signer", cert, "-inkey", key, "-passin", "file:" + pwfile, "-out", out_rsa])
    os.remove("_tmp.sf")
    return open(out_rsa, "rb").read()

def sign_bundle(src, dst, patches, cert, key, pwfile, signer="AIDERMAT"):
    """patches: {entry_name: fn(bytes)->bytes}. Writes a freshly JAR-signed copy."""
    zin = zipfile.ZipFile(src)
    entries = []
    for info in zin.infolist():
        if is_sig(info.filename) or info.filename.endswith("/"): continue
        data = zin.read(info.filename)
        if info.filename in patches: data = patches[info.filename](data)
        entries.append((info, data))
    manifest, main, secs = build_manifest([(i.filename, d) for i, d in entries])
    sf = build_sf(manifest, main, secs)
    rsa = sign_sf(sf, cert, key, pwfile, "_tmp.rsa"); os.remove("_tmp.rsa")
    if os.path.exists(dst): os.remove(dst)
    zout = zipfile.ZipFile(dst, "w")
    dt = entries[0][0].date_time
    for name, data in [("META-INF/MANIFEST.MF", manifest), (f"META-INF/{signer}.SF", sf), (f"META-INF/{signer}.RSA", rsa)]:
        zi = zipfile.ZipInfo(name, date_time=dt); zi.compress_type = zipfile.ZIP_DEFLATED
        zout.writestr(zi, data)
    for info, data in entries:
        zi = zipfile.ZipInfo(info.filename, date_time=info.date_time)
        zi.compress_type = info.compress_type; zi.external_attr = info.external_attr; zi.create_system = info.create_system
        zout.writestr(zi, data)
    zout.close(); zin.close()
    return manifest, sf

if __name__ == "__main__":
    # oracle test: regenerate MF/SF for the original bundle and compare
    src = sys.argv[1]
    z = zipfile.ZipFile(src)
    entries = [(i.filename, z.read(i.filename)) for i in z.infolist() if not is_sig(i.filename)]
    manifest, main, secs = build_manifest(entries)
    sf = build_sf(manifest, main, secs)
    print("MANIFEST.MF identical:", manifest == z.read("META-INF/MANIFEST.MF"))
    print("AIDERMAT.SF identical:", sf == z.read("META-INF/AIDERMAT.SF"))
    if manifest != z.read("META-INF/MANIFEST.MF"):
        a=manifest; b=z.read("META-INF/MANIFEST.MF"); k=next(i for i in range(min(len(a),len(b))) if a[i]!=b[i]); print(a[k-100:k+60]); print(b[k-100:k+60])
