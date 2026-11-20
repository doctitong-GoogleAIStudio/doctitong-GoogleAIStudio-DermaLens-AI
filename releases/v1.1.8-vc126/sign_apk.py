"""Sign aligned.apk with the Play upload key (v2 + v3), mirroring scripts/sign-release.ps1.
The keystore password is read by apksigner from pw.txt; it is never printed or passed as an argument."""
import os, subprocess
BT = os.path.join(os.environ["LOCALAPPDATA"], "Android", "Sdk", "build-tools", "36.1.0")
JAVA = r"C:\Program Files\Java\jre1.8.0_212\bin\java.exe"
OUT = r"C:\Users\User\Desktop\EMERGENT DEPLOYMENT\DermaLens AI\AI Dermatologist v1.1.8 vc126.apk"
apksigner = [JAVA, "-jar", os.path.join(BT, "lib", "apksigner.jar")]
subprocess.check_call(apksigner + ["sign", "--ks", "ks.p12", "--ks-type", "PKCS12", "--ks-key-alias", "aidermatologist",
                                   "--ks-pass", "file:pw.txt", "--key-pass", "file:pw2.txt",
                                   "--v2-signing-enabled", "true", "--v3-signing-enabled", "true",
                                   "--out", OUT, "aligned.apk"])
print("signed:", OUT)
r = subprocess.run(apksigner + ["verify", "--print-certs", "-v", OUT], capture_output=True, text=True)
print("\n".join(l for l in r.stdout.splitlines() if l.strip() and "WARNING" not in l))
