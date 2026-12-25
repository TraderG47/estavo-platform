#!/usr/bin/env python3
"""The admin channel's certificate: when it expires and its fingerprint, read over TLS from the live admin frontend (the key and the
certificate file are never opened), with an e-mail alert from alerts@ 30 days before it expires (once per certificate).

    ops/admin_cert.py check [--days 30]     print the expiry and the SHA-256 fingerprint; alert when it is within --days
Run daily from cron (~/estavo-cron). Spec 4.3, docs/admin-channel.md."""
import argparse
import datetime as dt
import json
import pathlib
import socket
import ssl
import sys

REPO = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "ops"))
import console  # noqa: E402
import license as lic  # noqa: E402
from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes  # noqa: E402

HOST = "master.admin.flexsource.internal"


def live_certificate(bind: str, port: int):
	ctx = ssl.create_default_context()
	ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE  # we read the certificate, we do not trust it here
	with socket.create_connection((bind, port), timeout=10) as s, ctx.wrap_socket(s, server_hostname=HOST) as tls:
		return x509.load_der_x509_certificate(tls.getpeercert(binary_form=True))


def status(cert, today: dt.date) -> dict:
	end = (getattr(cert, "not_valid_after_utc", None) or cert.not_valid_after).date()
	fp = cert.fingerprint(hashes.SHA256()).hex().upper()
	return {"expires": end.isoformat(), "days_left": (end - today).days, "sha256": ":".join(fp[i:i + 2] for i in range(0, len(fp), 2))}


def check(days: int, today: dt.date | None = None, cert=None, alert=None) -> dict:
	today = today or dt.date.today()
	if cert is None:
		bind = console.env_value("ESTAVO_ADMIN_BIND") or sys.exit("ESTAVO_ADMIN_BIND is not set")
		cert = live_certificate(bind, int(console.env_value("ESTAVO_ADMIN_PORT", "8044")))
	st = status(cert, today)
	if st["days_left"] <= days:
		(alert or (lambda k, s, b: lic.failure_once(k, s, b)))(
			f"admin-cert-{st['expires']}", f"ESTAVO admin certificate {'expired' if st['days_left'] < 0 else 'expires soon'}",
			f"The admin channel's certificate expires on {st['expires']} ({st['days_left']} days). Renew it as in docs/admin-channel.md "
			f"(Renewing the certificate), then check the new fingerprint on the Mac.")
	return st


def main():
	ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
	ap.add_argument("cmd", choices=["check"])
	ap.add_argument("--days", type=int, default=30)
	print(json.dumps(check(ap.parse_args().days)))


if __name__ == "__main__":
	main()
