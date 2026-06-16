#!/usr/bin/env python3
"""
Dump every non-archived Wild Apricot contact as JSON Lines.

Usage:
    export WA_API_KEY='***'
    python3 dump_contacts.py > contacts.jsonl

Each line is a JSON object representing one contact (all fields returned
by the API).  Zero pip dependencies.
"""

import os
import sys
import json
import base64
import urllib.request
import urllib.parse
import urllib.error

API_KEY = os.environ.get('WA_API_KEY')
if not API_KEY:
    print("FATAL: WA_API_KEY environment variable is required.", file=sys.stderr)
    sys.exit(1)

AUTH_URL = 'https://oauth.wildapricot.org/auth/token'
API_ENDPOINT = 'https://api.wildapricot.org'
PAGE_SIZE = 100


def api_get(url, token):
    """GET a JSON resource, return parsed result or None."""
    req = urllib.request.Request(url, headers={
        'Accept': 'application/json',
        'Authorization': f'Bearer {token}',
    })
    try:
        with urllib.request.urlopen(req) as resp:
            raw = resp.read().decode('utf-8')
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', errors='replace')[:200]
        print(f"HTTP {exc.code}: {detail}", file=sys.stderr)
        return None


def get_token(api_key):
    body = urllib.parse.urlencode({
        'grant_type': 'client_credentials', 'scope': 'auto',
    }).encode()
    b64 = base64.b64encode(f'APIKEY:{api_key}'.encode()).decode()
    req = urllib.request.Request(
        AUTH_URL, data=body,
        headers={
            'Authorization': f'Basic {b64}',
            'Content-Type': 'application/x-www-form-urlencoded',
        },
    )
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read().decode())['access_token']


def get_account_id(token):
    result = api_get(f'{API_ENDPOINT}/v2/accounts', token)
    if not result:
        raise RuntimeError('Could not retrieve account ID.')
    return result[0]['Id']


def main():
    token = get_token(API_KEY)
    account_id = get_account_id(token)
    print(f"Account ID: {account_id}", file=sys.stderr)

    base = f'{API_ENDPOINT}/v2/accounts/{account_id}/contacts'
    skip = 0
    total = 0

    while True:
        qs = urllib.parse.urlencode({
            '$async': 'false',
            '$filter': 'Archived eq false',
            '$top': PAGE_SIZE,
            '$skip': skip,
        })
        result = api_get(f'{base}?{qs}', token)
        if result is None:
            break

        batch = result.get('Contacts', [])
        for contact in batch:
            sys.stdout.write(json.dumps(contact, default=str) + '\n')

        total += len(batch)
        if len(batch) < PAGE_SIZE:
            break
        skip += PAGE_SIZE

    print(f"Wrote {total} contacts to stdout.", file=sys.stderr)


if __name__ == '__main__':
    main()