#!/usr/bin/env python3
"""
Automated Wild Apricot Contact Archival Script.

Replaces the manual process of:
  1. Exporting contacts CSV
  2. Exporting newsletter detail XLS
  3. Running a local script
  4. Re-importing the output CSV

Now all data is fetched directly from the Wild Apricot API and results
are applied in-place — no file handling needed.

Usage:
    export WA_API_KEY='***'
    python3 archive_contacts_automated.py                     # live run (archives via API)
    python3 archive_contacts_automated.py --output-csv out.csv  # dry-run, write CSV instead
    python3 archive_contacts_automated.py --help

Requires: stdlib only (urllib, json, os, base64, datetime, sys, csv, argparse).
Zero pip dependencies.
"""

import os
import sys
import json
import base64
import csv
import argparse
import urllib.request
import urllib.parse
import urllib.error
import datetime

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

parser = argparse.ArgumentParser(
    description='Archive disengaged lapsed/non-member contacts via Wild Apricot API.')
parser.add_argument(
    '--output-csv', metavar='FILE',
    help='Instead of archiving via the API, write selected contact IDs to this CSV '
         'file for comparison with the old script output.')
parser.add_argument(
    '--newsletters', type=int, metavar='N', default=6,
    help='Number of recent newsletters to check for engagement (default: 5). '
         'The script checks the last N manually-sent broadcast emails.')
parser.add_argument(
    '--subject-filter', type=str, metavar='PATTERN', default='UBSea News',
    help='Substring to match in email subject to identify newsletters '
         '(default: "UBSea News"). Set to empty string to check all manual emails.')
args = parser.parse_args()

API_KEY = os.environ.get('WA_API_KEY')
if not API_KEY:
    print("FATAL: WA_API_KEY environment variable is required.")
    sys.exit(1)

AUTH_URL = 'https://oauth.wildapricot.org/auth/token'
API_ENDPOINT = 'https://api.wildapricot.org'

# How many months back to look for newsletters to check engagement
NEWSLETTER_LOOKBACK_MONTHS = 6
# Page size for paginated contact list fetches
PAGE_SIZE = 100


# ---------------------------------------------------------------------------
# Low-level helpers
# ---------------------------------------------------------------------------

def _request(url, access_token, data=None, method=None):
    """Make a JSON API request.  Returns parsed dict/list or None on error."""
    headers = {
        'Accept': 'application/json',
        'Authorization': f'Bearer {access_token}',
    }
    body = None
    if data is not None:
        body = json.dumps(data).encode('utf-8')
        headers['Content-Type'] = 'application/json'

    if method is None:
        method = 'POST' if data is not None else 'GET'

    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req) as resp:
            raw = resp.read().decode('utf-8')
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode('utf-8', errors='replace')[:300]
        print(f"  HTTP {exc.code} on {url}: {detail}", file=sys.stderr)
        return None
    except urllib.error.URLError as exc:
        print(f"  Network error on {url}: {exc.reason}", file=sys.stderr)
        return None


# ---------------------------------------------------------------------------
# Authentication
# ---------------------------------------------------------------------------

def get_access_token(api_key):
    """Exchange an API key for a bearer token (OAuth2 client_credentials)."""
    body = urllib.parse.urlencode({
        'grant_type': 'client_credentials',
        'scope': 'auto',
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
        result = json.loads(resp.read().decode())
    return result['access_token']


def get_account_id(access_token):
    """Return the numeric account ID for this API key."""
    result = _request(f'{API_ENDPOINT}/v2/accounts', access_token)
    if not result:
        raise RuntimeError('Could not retrieve account ID.')
    return result[0]['Id']


# ---------------------------------------------------------------------------
# Contacts
# ---------------------------------------------------------------------------

def get_all_contacts(account_id, access_token):
    """Return every non-archived contact, paginating as needed."""
    base = f'{API_ENDPOINT}/v2/accounts/{account_id}/contacts'
    all_c = []
    skip = 0

    while True:
        qs = urllib.parse.urlencode({
            '$async': 'false',
            '$filter': 'Archived eq false',
            '$top': PAGE_SIZE,
            '$skip': skip,
        })
        result = _request(f'{base}?{qs}', access_token)
        if result is None:
            break

        batch = result.get('Contacts', [])
        all_c.extend(batch)
        if len(batch) < PAGE_SIZE:
            break
        skip += PAGE_SIZE

    return all_c


def _field_value(contact, system_code=None, field_name=None):
    """Extract a single contact field value by SystemCode or FieldName."""
    for fv in contact.get('FieldValues', []):
        if system_code and fv.get('SystemCode') == system_code:
            return fv.get('Value')
        if field_name and fv.get('FieldName') == field_name:
            return fv.get('Value')
    return None


def is_subscribed(contact):
    """Check whether a contact is subscribed to emails.

    Tries the system code first, then falls back to field name matches
    (the original CSV column name from manual exports).
    """
    raw = _field_value(contact, system_code='SubscribedToEmail',
                       field_name='Subscribed to emails')
    if raw is None:
        return True   # default = subscribed
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in ('true', 'yes', '1')


# ---------------------------------------------------------------------------
# Newsletter engagement
# ---------------------------------------------------------------------------

def get_recent_sent_emails(account_id, access_token):
    """Return recent manually-sent emails whose subject matches --subject-filter.

    Paginates through the SentEmails endpoint until we find enough
    newsletters or exhaust the lookback window.
    """
    cutoff = (
        datetime.datetime.now(datetime.timezone.utc) -
        datetime.timedelta(days=NEWSLETTER_LOOKBACK_MONTHS * 30)
    ).strftime('%Y-%m-%d')

    pattern = None
    if args.subject_filter:
        pattern = args.subject_filter.lower()

    url = f'{API_ENDPOINT}/v2/accounts/{account_id}/SentEmails'
    matched = []
    total_searched = 0
    pages_fetched = 0
    skip = 0
    page_size = 100

    while True:
        qs = urllib.parse.urlencode({
            '$filter': f'SentDate ge {cutoff} AND SendingType eq Manual',
            '$top': page_size,
            '$skip': skip,
        })
        result = _request(f'{url}?{qs}', access_token)
        if result is None:
            break

        emails = result if isinstance(result, list) else result.get('Emails', result.get('SentEmails', []))
        count = len(emails)
        pages_fetched += 1
        total_searched += count

        for e in emails:
            if pattern is None or pattern in (e.get('Subject') or '').lower():
                matched.append(e)

        if len(matched) >= args.newsletters:
            break
        if count < page_size:
            break
        if pages_fetched >= 30:
            break

        skip += page_size

    kept = matched[:args.newsletters]

    print(f"  Lookback window: {NEWSLETTER_LOOKBACK_MONTHS} months, "
          f"back to {cutoff}")
    if args.subject_filter:
        print(f"  Subject filter:  '{args.subject_filter}'")
    print(f"  Manual emails searched: {total_searched} "
          f"({pages_fetched} page(s))")
    if args.subject_filter:
        print(f"  Subject matches:        {len(matched)}")
    print(f"  Newsletters to check:    {len(kept)}")

    return kept


def get_non_clicker_ids(account_id, access_token, email_id):
    """Return set of ContactIds that did NOT click any link in this email.

    A contact is a "non-clicker" if none of the tracked links in the
    email received a click from them.
    """
    qs = urllib.parse.urlencode({
        'emailId': email_id,
        'LoadLinks': 'true',
    })
    url = f'{API_ENDPOINT}/v2/accounts/{account_id}/SentEmailRecipients?{qs}'
    result = _request(url, access_token)
    if result is None:
        return set()

    non = set()
    for r in result.get('Recipients', []):
        cid = r.get('ContactId')
        if cid is None:
            continue
        links = r.get('ClickedLinks', [])
        if not any(link.get('Clicked', False) for link in links):
            non.add(cid)
    return non


# ---------------------------------------------------------------------------
# Archival action
# ---------------------------------------------------------------------------

def archive_contact(account_id, contact_id, access_token):
    """Mark a single contact as archived by setting IsArchived=True.

    The pattern: GET the full contact, flip IsArchived in FieldValues,
    PUT the whole object back.
    """
    url = f'{API_ENDPOINT}/v2/accounts/{account_id}/contacts/{contact_id}'

    contact = _request(url, access_token)
    if contact is None:
        return False

    found = False
    for fv in contact.get('FieldValues', []):
        if fv.get('SystemCode') == 'IsArchived':
            fv['Value'] = True
            found = True
            break

    if not found:
        contact.setdefault('FieldValues', []).append({
            'SystemCode': 'IsArchived',
            'Value': True,
        })

    result = _request(url, access_token, data=contact, method='PUT')
    return result is not None


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    # ---- auth ---------------------------------------------------------------
    print("Authenticating with Wild Apricot API...")
    token = get_access_token(API_KEY)
    print("  OK  Token obtained.")
    account_id = get_account_id(token)
    print(f"  OK  Account ID: {account_id}")

    # ---- fetch contacts ----------------------------------------------------
    print(f"\nFetching all non-archived contacts...")
    contacts = get_all_contacts(account_id, token)
    print(f"  OK  {len(contacts)} contacts retrieved.")

    # ---- categorise --------------------------------------------------------
    active = []
    lapsed = []
    never_active = []
    other_status = []

    for c in contacts:
        status = c.get('Status')          # Active / Lapsed / …
        is_member = c.get('MembershipEnabled', False)

        if status == 'Active':
            active.append(c)
        elif status == 'Lapsed':
            lapsed.append(c)
        elif not is_member:
            never_active.append(c)
        else:
            other_status.append(c)

    print(f"  ├── Active members:      {len(active)}")
    print(f"  ├── Lapsed members:      {len(lapsed)}")
    print(f"  ├── Non-members:         {len(never_active)}")
    print(f"  └── Other:               {len(other_status)}")

    # ---- drop candidates ---------------------------------------------------
    drop_ids = set()
    for c in lapsed:
        drop_ids.add(c['Id'])
    for c in never_active:
        drop_ids.add(c['Id'])

    print(f"\nDrop candidates (lapsed + never-active): {len(drop_ids)}")
    if len(drop_ids) == 0:
        print("Nothing to archive.")
        _summary(len(contacts), 0, len(active))
        return

    # ---- criterion 1: unsubscribed ----------------------------------------
    to_archive = set()
    for c in contacts:
        if c['Id'] in drop_ids and not is_subscribed(c):
            to_archive.add(c['Id'])

    unsub_count = len(to_archive)
    print(f"  Non-subscribers in drop candidates: {unsub_count}")

    # ---- criterion 2: never click any recent newsletter --------------------
    print(f"\nFetching newsletters...")
    emails = get_recent_sent_emails(account_id, token)

    if args.subject_filter and not emails:
        print("\n  No newsletters matched the subject filter. Cannot assess")
        print("  engagement. Run again with a different --subject-filter or")
        print("  set it to empty to check all manual emails.")
        print("  Archiving skipped — no contacts were modified.\n")
        _summary(len(contacts), 0, len(active))
        return

    if emails:
        non_clicker_sets = []
        for i, em in enumerate(emails):
            eid = em.get('Id')
            if not eid:
                continue
            label = em.get('Subject') or em.get('Name') or f'Email #{eid}'
            print(f"  [{i+1}/{len(emails)}] {label[:60]}...")

            nc = get_non_clicker_ids(account_id, token, eid)
            if nc:
                non_clicker_sets.append(nc)
                print(f"         {len(nc)} non-clickers")

        if non_clicker_sets:
            # Intersection across ALL newsletters: contact must not have
            # clicked in any of them to be considered disengaged.
            never_click_any = non_clicker_sets[0]
            for s in non_clicker_sets[1:]:
                never_click_any = never_click_any & s

            eligible = never_click_any & drop_ids
            before = len(to_archive)
            to_archive |= eligible
            print(f"  Disengaged non-clickers eligible: {len(eligible)} "
                  f"(new archives: {len(to_archive) - before})")

    total_to_archive = len(to_archive)
    print(f"\nTotal contacts to archive: {total_to_archive}")

    # ---- execute archival --------------------------------------------------
    if args.output_csv:
        # Dry-run mode: write CSV matching old script output format
        # Columns: "User ID", "Archived" (with value "yes")
        if total_to_archive == 0:
            print("\nNo contacts to archive — CSV would be empty (header only).")

        with open(args.output_csv, 'w', newline='') as f:
            writer = csv.writer(f)
            writer.writerow(['User ID', 'Archived'])
            for cid in sorted(to_archive):
                writer.writerow([cid, 'yes'])

        print(f"\nWrote {total_to_archive} IDs to {args.output_csv}")
        archived = total_to_archive
        failed = 0
    else:
        archived = 0
        failed = 0
        for cid in sorted(to_archive):
            print(f"  Archiving contact {cid}...", end=' ')
            sys.stdout.flush()
            if archive_contact(account_id, cid, token):
                print("OK")
                archived += 1
            else:
                print("FAILED")
                failed += 1

    # ---- summary -----------------------------------------------------------
    _summary(len(contacts), archived, len(active), failed=failed,
             attempted=total_to_archive)


def _summary(total_contacts, archived, active_count, failed=0, attempted=0):
    print()
    print("=" * 54)
    print("  SUMMARY")
    print("=" * 54)
    print(f"  Contacts in system (non-archived): {total_contacts}")
    print(f"  Archived this run:                 {archived}")
    if failed:
        print(f"  Failed to archive:                 {failed}")
    print(f"  Active members remaining:          {active_count}")
    remaining = total_contacts - archived
    print(f"  Total contacts after clean-up:     {remaining}")
    print("=" * 54)


if __name__ == '__main__':
    main()
