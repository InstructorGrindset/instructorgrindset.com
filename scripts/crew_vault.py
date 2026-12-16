"""Encrypt the crew hub data for /crew/<slug>/vault.json.

Usage: HSIM_PASS=... python scripts/crew_vault.py plain.json crew/<slug>/vault.json

The passphrase never lives in this repository. The browser derives the same
key with PBKDF2-SHA256 and decrypts with AES-GCM (Web Crypto).
"""
import base64, json, os, re, sys, unicodedata
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

ITER = 310000


def norm(p: str) -> str:
    return re.sub(r"[^a-z0-9]", "", unicodedata.normalize("NFKC", p).lower())


def main(src: str, dst: str) -> None:
    pw = os.environ.get("HSIM_PASS")
    if not pw:
        sys.exit("set HSIM_PASS")
    salt, iv = os.urandom(16), os.urandom(12)
    key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=ITER).derive(norm(pw).encode())
    with open(src, "rb") as f:
        plain = f.read()
    json.loads(plain)  # must be valid JSON
    ct = AESGCM(key).encrypt(iv, plain, None)
    b = lambda x: base64.b64encode(x).decode()
    with open(dst, "w") as f:
        json.dump({"v": 1, "kdf": "PBKDF2-SHA256", "iter": ITER, "salt": b(salt), "iv": b(iv), "ct": b(ct)}, f)
        f.write("\n")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
