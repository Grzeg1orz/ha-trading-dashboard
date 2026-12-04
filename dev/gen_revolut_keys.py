"""Generate an Ed25519 key pair for Revolut X (works where `openssl genpkey -algorithm ed25519` does not, e.g. macOS LibreSSL).

    python3 -m venv .venv && .venv/bin/pip install cryptography
    .venv/bin/python dev/gen_revolut_keys.py [output_dir]

Writes revolut_private.pem (PKCS#8, chmod 600) and revolut_public.pem, and prints the public key
to paste into Revolut X. The private key never leaves your machine - copy it only to the add-on's config dir.
"""
import os
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

out = sys.argv[1] if len(sys.argv) > 1 else "."
priv_path = os.path.join(out, "revolut_private.pem")
pub_path = os.path.join(out, "revolut_public.pem")
if os.path.exists(priv_path):
    raise SystemExit("%s already exists - refusing to overwrite" % priv_path)

key = Ed25519PrivateKey.generate()
pem_priv = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                             serialization.NoEncryption())
pem_pub = key.public_key().public_bytes(serialization.Encoding.PEM,
                                        serialization.PublicFormat.SubjectPublicKeyInfo)
fd = os.open(priv_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "wb") as fh:
    fh.write(pem_priv)
with open(pub_path, "wb") as fh:
    fh.write(pem_pub)

print("Private key: %s (keep secret)" % priv_path)
print("Public key:  %s - paste this into Revolut X:\n" % pub_path)
print(pem_pub.decode())
