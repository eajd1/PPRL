"""Test the current mTLS registry through an isolated synthetic Compose stack.

This test never touches the running demo or its volumes. Synthetic credentials are retained
under ignored .test-artifacts; remove them according to local test-data policy.
"""
import os
from pathlib import Path
import subprocess
import sys
import uuid


def main():
    root = Path(__file__).resolve().parents[1]
    os.chdir(root)
    # Refuse to reuse or delete any pre-existing project resources, including
    # orphaned volumes left by an earlier interrupted run.
    label = "label=com.docker.compose.project=pprl-security-test"
    for command in (("ps", "-a"), ("volume", "ls"), ("network", "ls")):
        result = subprocess.run(["docker", *command, "--filter", label, "-q"],
                                check=True, capture_output=True, text=True)
        if result.stdout.strip():
            raise SystemExit("Existing pprl-security-test resources found; inspect and remove them before retrying")
    credentials = root / ".test-artifacts" / f"registry-check-{uuid.uuid4().hex}"
    subprocess.run([sys.executable, "tests/prepare_integration_credentials.py", str(credentials)], check=True)
    env = {**os.environ, "REGISTRY_TEST_CERTS": str(credentials)}
    compose = ["docker", "compose", "-p", "pprl-security-test", "-f", "tests/compose.registry-integration.yaml"]
    try:
        subprocess.run(compose + ["up", "-d", "--build"], env=env, check=True)
        result = subprocess.run([sys.executable, "-m", "pytest", "tests/test_registry_mtls_integration.py",
                                 "-q", "--tb=short", "-p", "no:cacheprovider"], env=env)
        if result.returncode:
            subprocess.run(compose + ["logs", "--tail", "80"], env=env, check=False)
        return result.returncode
    finally:
        # Only this explicitly named test project uses these disposable volumes.
        subprocess.run(compose + ["down", "--volumes"], env=env, check=False)


if __name__ == "__main__":
    sys.exit(main())
