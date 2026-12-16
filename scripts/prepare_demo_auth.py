"""Create local browser and adapter credentials for the synthetic demo."""
import argparse
from pathlib import Path
import secrets
import subprocess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("secrets/simulation"))
    args = parser.parse_args()
    if args.output.exists() and any(args.output.iterdir()):
        raise SystemExit("Refusing to overwrite existing simulation credentials")
    args.output.mkdir(parents=True, exist_ok=True)
    adapter_token = secrets.token_urlsafe(48)
    password = secrets.token_urlsafe(24)
    hashed = subprocess.run(["openssl", "passwd", "-apr1", "-stdin"], input=password + "\n",
                            text=True, capture_output=True, check=True).stdout.strip()
    files = {"adapter-token": adapter_token, "users.htpasswd": f"demo:{hashed}",
             "browser-credentials.txt": f"Username: demo\nPassword: {password}\n"}
    for name, content in files.items():
        path = args.output / name
        path.write_text(content, encoding="ascii")
        path.chmod(0o600)
    print(f"Created protected demo credentials in {args.output}; browser login is in browser-credentials.txt.")


if __name__ == "__main__":
    main()
