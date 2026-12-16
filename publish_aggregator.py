import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import yaml

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
READBACK_ATTEMPTS = 24
READBACK_INTERVAL_SECONDS = 5


def opener(proxy):
    if proxy:
        return urllib.request.build_opener(urllib.request.ProxyHandler({'http': proxy, 'https': proxy}))
    return urllib.request.build_opener()


def fetch(op, req, timeout=90, tries=5):
    """Retry transient failures; a full-content PATCH is idempotent."""
    last = None
    for i in range(tries):
        try:
            return op.open(req, timeout=timeout)
        except urllib.error.HTTPError:
            raise
        except Exception as e:
            last = e
            # Exception text can contain the capability URL; log only its type.
            print('  retry %d/%d after %s' % (i + 1, tries, type(e).__name__))
            time.sleep(3 * (i + 1))
    raise last


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--sub', default='Aggregator')
    ap.add_argument('--verified', default='')
    ap.add_argument('--backend', default='', help='Sub-Store base URL; prefer NODE_SUBSCRIPTION_BACKEND_URL')
    ap.add_argument('--proxy', default='', help='Optional HTTP(S) proxy; prefer NODE_SUBSCRIPTION_PROXY')
    a = ap.parse_args()
    backend = (a.backend or os.environ.get('NODE_SUBSCRIPTION_BACKEND_URL', '')).strip().rstrip('/')
    proxy = (a.proxy or os.environ.get('NODE_SUBSCRIPTION_PROXY', '')).strip()
    parsed = urllib.parse.urlsplit(backend)
    if parsed.scheme != 'https' or not parsed.netloc:
        print('FAILED: backend URL is missing or not HTTPS (set NODE_SUBSCRIPTION_BACKEND_URL)')
        return 2
    root = os.path.dirname(os.path.abspath(__file__))
    vf = a.verified
    if not vf:
        latest = json.loads(Path(root, 'output', 'latest.json').read_text(encoding='utf-8'))
        vf = latest.get('verified_file') or ''
    if not vf or not os.path.isfile(vf):
        print('FAILED: verified file missing')
        return 2
    content = Path(vf).read_text(encoding='utf-8')
    try:
        doc = yaml.safe_load(content)
        n = len(doc.get('proxies') or [])
    except Exception as e:
        print('FAILED: yaml parse error', type(e).__name__)
        return 2
    if n < 1:
        print('FAILED: no proxies in verified file')
        return 2

    op = opener(proxy)
    uri = backend + '/api/sub/' + urllib.parse.quote(a.sub, safe='')
    body = json.dumps({'content': content, 'noCache': True}).encode('utf-8')
    req = urllib.request.Request(uri, data=body, method='PATCH', headers={
        'Content-Type': 'application/json; charset=utf-8', 'User-Agent': UA, 'Accept': 'application/json'})
    try:
        resp = json.load(fetch(op, req))
    except urllib.error.HTTPError as e:
        print('FAILED: patch http', e.code)
        return 2
    except Exception as e:
        print('FAILED: patch request', type(e).__name__)
        return 2
    if resp.get('status') != 'success':
        print('FAILED: patch status was not success')
        return 2
    print('PATCH sent: %d proxies, %d chars -> %s' % (n, len(content), a.sub))

    greq = urllib.request.Request(uri, headers={'User-Agent': UA, 'Accept': 'application/json'})
    expected = json.dumps(yaml.safe_load(content), sort_keys=True, ensure_ascii=False)
    matched = False
    for attempt in range(1, READBACK_ATTEMPTS + 1):
        remote, rn, remote_norm = '', -1, None
        try:
            back = json.load(fetch(op, greq))
            remote = (back.get('data') or {}).get('content') or ''
            rdoc = yaml.safe_load(remote)
            if isinstance(rdoc, dict):
                rn = len(rdoc.get('proxies') or [])
                remote_norm = json.dumps(rdoc, sort_keys=True, ensure_ascii=False)
            if remote_norm == expected:
                matched = True
                break
            reason = 'remote has %d proxies' % rn
        except urllib.error.HTTPError as e:
            print('FAILED: readback http', e.code)
            return 2
        except Exception as e:
            reason = type(e).__name__
        if attempt < READBACK_ATTEMPTS:
            print('  readback pending %d/%d: %s; retrying in %ds' % (attempt, READBACK_ATTEMPTS, reason, READBACK_INTERVAL_SECONDS))
            time.sleep(READBACK_INTERVAL_SECONDS)
    if not matched:
        if not remote:
            print('FAILED: remote content empty after patch')
            return 2
        print('remote now: %d proxies, %d chars' % (rn, len(remote)))
        if rn != n:
            print('FAILED: VERIFY FAILED proxy count %d != %d' % (rn, n))
            return 2
        norm = lambda s: json.dumps(yaml.safe_load(s), sort_keys=True, ensure_ascii=False)
        print('content exact match:', remote.strip() == content.strip(), '| yaml-equivalent:', norm(remote) == expected)
        print('FAILED: VERIFY FAILED content differs')
        return 2
    print('remote now: %d proxies, %d chars (readback %d/%d)' % (rn, len(remote), attempt, READBACK_ATTEMPTS))
    print('content exact match:', remote.strip() == content.strip(), '| yaml-equivalent:', True)
    print('PATCHED sub:', a.sub, '| sha256(local):', hashlib.sha256(content.encode('utf-8')).hexdigest())
    print('publish OK ->', a.sub)
    return 0


if __name__ == '__main__':
    sys.exit(main())
