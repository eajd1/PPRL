"""Back up the existing single-machine demo databases before migration.

The resulting files may contain sensitive data. Store them in a protected,
ignored directory and test restoration separately. This script does not stop
containers or remove any database volumes.
"""
import argparse
from pathlib import Path
import subprocess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New or empty protected backup directory")
    args = parser.parse_args()
    if args.output.exists() and any(args.output.iterdir()):
        raise SystemExit("Refusing to overwrite an existing backup")
    args.output.mkdir(parents=True, exist_ok=True)
    databases = (("broker", "pprl-postgres-1"), ("hospital1", "pprl-hospital-postgres-1"),
                 ("hospital2", "pprlhospital2-hospital-postgres-1"),
                 ("hospital3", "pprlhospital3-hospital-postgres-1"))
    for name, container in databases:
        running = subprocess.run(["docker", "inspect", "--format", "{{.State.Running}}", container],
                                 capture_output=True, text=True)
        if running.returncode or running.stdout.strip() != "true":
            if name in {"broker", "hospital1"}:
                raise SystemExit(f"Required demo database {container} is not running")
            print(f"Skipped absent {name} demo database")
            continue
        output = args.output / f"{name}.dump"
        with output.open("xb") as handle:
            subprocess.run(["docker", "exec", container, "sh", "-c",
                'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc'], stdout=handle, check=True)
        print(f"Backed up {name} database to {output}")


if __name__ == "__main__":
    main()
