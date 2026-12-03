#!/usr/bin/env python3
"""Build and atomically install the narrow, ad-hoc signed Keychain reader."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile


SOURCE = Path(__file__).with_name("keychain.c")
DESTINATION = Path.home() / ".agents/bin/browser-session-keychain"
IDENTIFIER = "local.matvey.browser-session-keychain"


def digest(path):
    return hashlib.sha256(path.read_bytes()).digest()


def build(destination):
    destination = Path(destination).expanduser().absolute()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix=".browser-session-keychain-", dir=destination.parent,
    ) as directory:
        # The linker includes the output basename in LC_UUID. A fixed basename
        # makes an unchanged build byte-identical without omitting the UUID.
        temporary = Path(directory) / "browser-session-keychain"
        subprocess.run([
            "xcrun", "clang", "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
            "-Wno-deprecated-declarations", "-fstack-protector-strong",
            "-Wl,-no_adhoc_codesign,-reproducible",
            str(SOURCE), "-framework", "Security", "-framework",
            "CoreFoundation", "-o", str(temporary),
        ], check=True)
        os.chmod(temporary, 0o700)
        subprocess.run([
            "/usr/bin/codesign", "--force", "--sign", "-", "--identifier",
            IDENTIFIER, "--timestamp=none", str(temporary),
        ], check=True)
        subprocess.run([
            "/usr/bin/codesign", "--verify", "--strict", str(temporary),
        ], check=True)
        if destination.is_file() and digest(temporary) == digest(destination):
            return False
        os.replace(temporary, destination)
        return True


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Rebuilding changed code can require a new Keychain Always Allow "
               "confirmation. Identical signed bytes keep the existing executable. "
               "This command does not access Keychain or change its access rules.",
    )
    parser.add_argument("--destination", type=Path, default=DESTINATION)
    arguments = parser.parse_args()
    changed = build(arguments.destination)
    print("Installed signed Keychain helper." if changed else
          "Signed helper unchanged; existing executable preserved.")


if __name__ == "__main__":
    main()
