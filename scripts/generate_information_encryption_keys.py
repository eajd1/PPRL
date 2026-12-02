"""Add application-encryption keys to existing hospital credential bundles."""
from pathlib import Path
import shutil
import subprocess


ROOT = Path(__file__).resolve().parents[1] / "certs" / "unified"
HOSPITALS = ("hospital1", "hospital2", "hospital3")


def run(*args):
    subprocess.run(["openssl", *map(str, args)], check=True, capture_output=True)


def main():
    targets = [ROOT / site / "encryption.key" for site in HOSPITALS]
    if any(path.exists() for path in targets):
        if not all(path.exists() and path.with_suffix(".pub").exists() for path in targets):
            raise SystemExit("Partial encryption-key set found; refusing to overwrite it")
    else:
        for private in targets:
            run("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072", "-out", private)
            run("pkey", "-in", private, "-pubout", "-out", private.with_suffix(".pub"))
    for site in HOSPITALS:
        peers = ROOT / site / "peers"
        peers.mkdir(exist_ok=True)
        for peer in HOSPITALS:
            shutil.copyfile(ROOT / peer / "encryption.pub", peers / f"{peer}.pub")
    print("Hospital application-encryption keys are ready.")


if __name__ == "__main__":
    main()
