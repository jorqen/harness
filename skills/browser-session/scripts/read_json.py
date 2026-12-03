#!/usr/bin/env python3
"""Read a complete JSON GET response using an optional Netscape cookie jar.

Only a successful final response replaces --output. Redirects and authentication
belong to the live browser. curl owns cookie scope; jq receives JSON over stdin.
"""
import argparse
import ipaddress
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit


class ReadError(Exception):
    """A fixed diagnostic code that never contains remote or credential data."""


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ReadError("invalid_arguments")


def positive_seconds(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise ValueError("must be positive and finite")
    return number


def remaining(deadline):
    seconds = deadline - time.monotonic()
    if seconds <= 0:
        raise ReadError("timeout")
    return seconds


def run(command, deadline, **kwargs):
    try:
        return subprocess.run(command, capture_output=True, timeout=remaining(deadline),
                              shell=False, **kwargs)
    except subprocess.TimeoutExpired:
        raise ReadError("timeout") from None
    except FileNotFoundError:
        raise ReadError("missing_dependency") from None
    except OSError:
        raise ReadError("process_error") from None


def validate_url(url):
    try:
        parsed = urlsplit(url)
        host = parsed.hostname
        if not host or parsed.username is not None or parsed.password is not None:
            raise ValueError()
        parsed.port  # Reject malformed ports before invoking curl.
        if any(ord(char) < 33 for char in url):
            raise ValueError()
        try:
            loopback = ipaddress.ip_address(host).is_loopback
        except ValueError:
            loopback = host.lower() == "localhost"
        if parsed.scheme != "https" and not (parsed.scheme == "http" and loopback):
            raise ValueError()
        return host, loopback
    except ValueError:
        raise ReadError("invalid_url") from None


def get_response(args, deadline, loopback, metadata):
    command = ["curl", "--disable", "--silent", "--show-error", "--globoff",
               "--request", "GET", "--proto", "=http,https", "--no-location",
               "--max-time", str(remaining(deadline)), "--write-out", "\n%{http_code}",
               "--url", args.url]
    if loopback:
        command += ["--noproxy", "*"]
    if args.cookies:
        # A stream avoids curl treating a filename containing '=' as Cookie data.
        try:
            with open(Path(args.cookies).expanduser(), "rb") as jar:
                response = run(command + ["--cookie", "-"], deadline, stdin=jar)
        except OSError:
            raise ReadError("cookie_file_error") from None
    else:
        response = run(command, deadline, stdin=subprocess.DEVNULL)
    if response.returncode:
        metadata["curl_exit"] = response.returncode
        raise ReadError("timeout" if response.returncode == 28 else "network_error")
    raw, separator, status = response.stdout.rpartition(b"\n")
    if not separator or len(status) != 3 or not status.isdigit() or not 100 <= int(status) <= 599:
        raise ReadError("invalid_http_response")
    metadata.update(status=int(status), bytes=len(raw))
    return raw


def get_json(args, deadline, loopback, metadata):
    raw = get_response(args, deadline, loopback, metadata)
    if 300 <= metadata["status"] < 400:
        raise ReadError("redirect_requires_browser")
    if metadata["status"] in (401, 403):
        raise ReadError("authentication_or_permission_required")
    if metadata["status"] == 429:
        raise ReadError("rate_limited")
    if not 200 <= metadata["status"] < 300:
        raise ReadError("http_error")
    try:
        def reject_constant(value):
            raise ValueError()
        json.loads(raw.decode("utf-8-sig"), parse_constant=reject_constant)
    except (ValueError, RecursionError):
        raise ReadError("invalid_json") from None
    remaining(deadline)
    return raw


def jq(raw, expression, deadline):
    result = run(["jq", "--compact-output", "--", expression], deadline, input=raw)
    if result.returncode:
        # jq diagnostics can include values from the input or the filter itself.
        raise ReadError("jq_error")
    return result.stdout


def condition_met(raw, expression, deadline):
    try:
        result = json.loads(jq(raw, expression, deadline))
    except (ValueError, RecursionError):
        raise ReadError("predicate_must_return_one_boolean") from None
    if not isinstance(result, bool):
        raise ReadError("predicate_must_return_one_boolean")
    return result


def save_atomic(path, raw):
    temporary = None
    try:
        fd, temporary = tempfile.mkstemp(prefix=".browser-session-", dir=path.parent)
        with os.fdopen(fd, "wb") as destination:
            os.fchmod(destination.fileno(), 0o600)
            destination.write(raw)
            destination.flush()
            os.fsync(destination.fileno())
        os.replace(temporary, path)
    except OSError:
        raise ReadError("output_file_error") from None
    finally:
        if temporary is not None and os.path.exists(temporary):
            os.unlink(temporary)


def main(argv=None):
    metadata = {"ok": False, "hostname": None, "status": None, "bytes": 0,
                "attempts": 0, "output": None, "output_updated": False}
    try:
        parser = Parser(description=__doc__)
        parser.add_argument("--url", required=True)
        parser.add_argument("--cookies", help="Netscape cookie jar; omitted for public JSON")
        parser.add_argument("--output", required=True, help="private raw JSON file, replaced atomically")
        parser.add_argument("--jq", help="jq filter; selected JSON is written to stdout")
        parser.add_argument("--until", help="jq expression returning exactly one boolean")
        parser.add_argument("--timeout", type=positive_seconds, default=30)
        parser.add_argument("--interval", type=positive_seconds, default=2)
        args = parser.parse_args(argv)
        host, loopback = validate_url(args.url)
        output = Path(args.output).expanduser().absolute()
        metadata.update(hostname=host, output=str(output))
        if args.cookies:
            try:
                if output.resolve() == Path(args.cookies).expanduser().resolve():
                    raise ReadError("output_is_cookie_file")
            except OSError:
                raise ReadError("cookie_file_error") from None
        deadline = time.monotonic() + args.timeout
        while True:
            remaining(deadline)
            metadata["attempts"] += 1
            raw = get_json(args, deadline, loopback, metadata)
            if args.until is None or condition_met(raw, args.until, deadline):
                selected = jq(raw, args.jq, deadline) if args.jq is not None else None
                remaining(deadline)
                save_atomic(output, raw)
                metadata.update(ok=True, output_updated=True)
                encoded = json.dumps(metadata, ensure_ascii=True, separators=(",", ":"))
                print(encoded, file=sys.stderr)
                if selected is None:
                    print(encoded)
                else:
                    sys.stdout.buffer.write(selected)
                return 0
            time.sleep(min(args.interval, remaining(deadline)))
    except ReadError as error:
        metadata["error"] = str(error)
        print(json.dumps(metadata, ensure_ascii=True, separators=(",", ":")), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
