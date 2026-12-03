#!/usr/bin/env python3
"""Generate student JWTs for the seeded benchmark accounts."""

import argparse
import base64
import hashlib
import hmac
import json
import os
import time


DEFAULT_SECRET = "dev-only-change-me-at-least-32-bytes-long"
DEFAULT_OUTPUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tokens.json")


def base64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=")


def sign_token(user_id, now, secret):
    header = base64url(b'{"alg":"HS256","typ":"JWT"}')
    payload = {"sub": str(user_id), "role": "student", "iat": now, "exp": now + 43200}
    encoded_payload = base64url(json.dumps(payload, separators=(",", ":")).encode())
    message = header + b"." + encoded_payload
    signature = hmac.new(secret, message, hashlib.sha256).digest()
    return (message + b"." + base64url(signature)).decode("ascii")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--count", type=int, default=500)
    parser.add_argument("--start-id", type=int, default=2)
    parser.add_argument("--secret", default=os.environ.get("JWT_SECRET") or DEFAULT_SECRET)
    parser.add_argument("--output", default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    if args.count < 1:
        parser.error("--count must be positive")
    if args.start_id < 1 or args.start_id + args.count > 2**63:
        parser.error("student IDs must be positive signed 64-bit integers")

    now = int(time.time())
    secret = args.secret.encode()
    tokens = [
        sign_token(user_id, now, secret)
        for user_id in range(args.start_id, args.start_id + args.count)
    ]
    os.umask(0o077)
    with open(args.output, "w", encoding="utf-8") as output:
        json.dump(tokens, output)
        output.write("\n")


if __name__ == "__main__":
    main()
