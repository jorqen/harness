#!/usr/bin/env python3
"""A no-UI GET adapter with the shared Browser Session response envelope."""
import base64
import json
from pathlib import Path
import sys
import time

from read_json import Parser, ReadError, get_response, positive_seconds, save_atomic, validate_url


def envelope(url, status, raw=b'', auth_required=False):
    if raw and not isinstance(raw, bytes):
        raise TypeError('body must be bytes')
    try:
        body, encoding = raw.decode('utf-8'), 'text'
    except UnicodeDecodeError:
        body, encoding = base64.b64encode(raw).decode('ascii'), 'base64'
    return {'status': status, 'url': url, 'body': body, 'body_encoding': encoding,
            'auth_required': auth_required}


def main(argv=None):
    metadata = {'status': None, 'hostname': None}
    url = None
    try:
        parser = Parser(description=__doc__)
        parser.add_argument('--url', required=True)
        parser.add_argument('--cookies', help='prepared Netscape jar; never modified')
        parser.add_argument('--timeout', type=positive_seconds, default=30)
        parser.add_argument('--output', help='private complete response envelope; stdout is only a receipt')
        args = parser.parse_args(argv)
        hostname, loopback = validate_url(args.url)
        url = args.url
        metadata['hostname'] = hostname
        output = Path(args.output).expanduser().absolute() if args.output else None
        if output and args.cookies and output.resolve() == Path(args.cookies).expanduser().resolve():
            raise ReadError('output_is_cookie_file')
        raw = get_response(args, time.monotonic() + args.timeout, loopback, metadata)
        status = metadata['status']
        # Do not return login pages or the Location header of an authentication redirect.
        hidden = status in (401, 403) or 300 <= status < 400
        payload = envelope(url, status, b'' if hidden else raw, status == 401)
        serialized = json.dumps(payload, ensure_ascii=False)
        if output:
            save_atomic(output, (serialized + '\n').encode())
            print(json.dumps({'status': status, 'auth_required': payload['auth_required'],
                              'output': str(output), 'output_updated': True}))
        else:
            print(serialized)
        return 3 if status == 401 else 0
    except ReadError as error:
        print(json.dumps(envelope(url, metadata['status'])))
        print(json.dumps({'error': str(error), **metadata}), file=sys.stderr)
        return 4


if __name__ == '__main__':
    raise SystemExit(main())
