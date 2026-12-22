#!/usr/bin/env python3
"""Declare Cloudflare Access for an arbitrary self-hosted app using CF_PARENT_TOKEN.

This lives in the active Cloudflare operations repo (cloudflare-os) because
`link-seek/infra` is archived/read-only. It creates a One-time PIN IdP if none
exists, a self-hosted Access application with an inline email allowlist, and a
proxied DNS A record. `plan` is read-only; `apply` performs writes.

No secret is printed and none is persisted.
"""

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = "https://api.cloudflare.com/client/v4"
ZONE_NAME = os.environ.get("CF_ZONE_NAME", "linkseek.net.cn")
APP_NAME = os.environ.get("CF_APP_NAME", "Cognee UI")
APP_HOST = os.environ.get("CF_APP_HOST", "cognee.linkseek.net.cn")
APP_EMAILS = [x.strip() for x in os.environ.get("CF_APP_EMAILS", "").split(",") if x.strip()]
ORIGIN_IP = os.environ.get("CF_APP_ORIGIN_IP", "120.77.76.20")
MODE = os.environ.get("CF_ACCESS_MODE", "plan")


def api(token, method, path, body=None):
    headers = {"Authorization": "Bearer " + token}
    data = None
    if body is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(body).encode()
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.load(resp or b"{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.load(exc.read() or b"{}")
        except Exception:
            return exc.code, {}


def fail(message, status=None, body=None):
    print("FAIL:", message)
    if status is not None:
        print("status:", status)
    if body:
        print("body:", json.dumps(body)[:500])
    raise SystemExit(1)


def main():
    token = os.environ.get("CF_PARENT_TOKEN", "").strip()
    if not token:
        fail("CF_PARENT_TOKEN is empty")
    if MODE not in ("plan", "apply"):
        fail(f"unknown mode {MODE}")
    if MODE == "apply" and not APP_EMAILS:
        fail("CF_APP_EMAILS is empty")

    st, zones = api(token, "GET", "/zones?name=" + urllib.parse.quote(ZONE_NAME))
    if not (isinstance(zones, dict) and zones.get("success") and zones.get("result")):
        fail("read zone", st, zones)
    zone = zones["result"][0]
    zone_id = zone["id"]
    account_id = (zone.get("account") or {}).get("id")
    if not account_id:
        fail("zone has no account id")
    print("zone:", ZONE_NAME, zone_id, "account:", account_id)

    st, apps = api(token, "GET", f"/accounts/{account_id}/access/apps")
    if not (isinstance(apps, dict) and apps.get("success")):
        fail("list access apps (token needs Access: Apps and Policies read)", st, apps)
    existing = next((a for a in (apps.get("result") or []) if str(a.get("domain", "")).lower() == APP_HOST.lower()), None)
    print("access app:", existing.get("id") if existing else "missing")

    st, idps = api(token, "GET", f"/accounts/{account_id}/access/identity_providers")
    if not (isinstance(idps, dict) and idps.get("success")):
        fail("list identity providers", st, idps)
    otp = next((i for i in (idps.get("result") or []) if str(i.get("type", "")) == "onetimepin"), None)
    print("one-time PIN provider:", otp.get("id") if otp else "missing")

    st, records = api(token, "GET", f"/zones/{zone_id}/dns_records?per_page=100&name=" + urllib.parse.quote(APP_HOST))
    if not (isinstance(records, dict) and records.get("success")):
        fail("list dns", st, records)
    dns = next((r for r in (records.get("result") or []) if r.get("name") == APP_HOST), None)
    print("dns record:", dns.get("id") if dns else "missing", "proxied=", dns.get("proxied") if dns else None)

    if MODE == "plan":
        print("plan: no changes made")
        return 0

    if not otp:
        st, r = api(token, "POST", f"/accounts/{account_id}/access/identity_providers", {
            "name": "One-time PIN",
            "type": "onetimepin",
            "config": {},
        })
        if not (isinstance(r, dict) and r.get("success")):
            fail("create one-time PIN provider", st, r)
        otp = r["result"]
        print("created one-time PIN provider:", otp.get("id"))

    if existing:
        app = existing
        print("reusing access app:", app.get("id"))
    else:
        body = {
            "name": APP_NAME,
            "domain": APP_HOST,
            "type": "self_hosted",
            "session_duration": "8h",
            "allowed_idps": [otp["id"]] if otp and otp.get("id") else [],
            "auto_redirect_to_identity": False,
            "app_launcher_visible": False,
            "policies": [{
                "name": "Cognee UI admins",
                "decision": "allow",
                "include": [{"email": {"email": e}} for e in APP_EMAILS],
            }],
        }
        st, r = api(token, "POST", f"/accounts/{account_id}/access/apps", body)
        if not (isinstance(r, dict) and r.get("success")):
            fail("create access app", st, r)
        app = r["result"]
        print("created access app:", app.get("id"), "aud:", app.get("aud"))

    if not dns:
        st, r = api(token, "POST", f"/zones/{zone_id}/dns_records", {
            "type": "A",
            "name": APP_HOST,
            "content": ORIGIN_IP,
            "proxied": True,
            "ttl": 1,
            "comment": "cognee-ui access entry (cloudflare-os)",
        })
        if not (isinstance(r, dict) and r.get("success")):
            fail("create dns record", st, r)
        print("created dns record:", r["result"].get("id"))
    elif not dns.get("proxied") or dns.get("content") != ORIGIN_IP:
        st, r = api(token, "PUT", f"/zones/{zone_id}/dns_records/{dns['id']}", {
            "type": "A",
            "name": APP_HOST,
            "content": ORIGIN_IP,
            "proxied": True,
            "ttl": 1,
            "comment": dns.get("comment") or "cognee-ui access entry (cloudflare-os)",
        })
        if not (isinstance(r, dict) and r.get("success")):
            fail("update dns record", st, r)
        print("updated dns record:", dns["id"])
    else:
        print("dns already correct:", dns["id"])

    print("done: app=%s host=%s" % (app.get("id"), APP_HOST))
    return 0


if __name__ == "__main__":
    sys.exit(main())
