"""NETAVO's webhook on estavo-hooks (spec netavo section 7): routing by connection id, signature, replay window, rotation overlap, dedupe, forwarding."""

import hashlib
import hmac
import json
import pathlib
import sys
import time
import unittest

HERE = pathlib.Path(__file__).resolve()
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE.parents[1]))

from test_hooks import FakeResponse, HooksBase  # noqa: E402
from estavo_hooks import netavo  # noqa: E402

SECRET, OLD = "netavo-secret-for-tests", "netavo-old-secret-for-tests"


def sign(raw: bytes, secret=SECRET, t=None, key="v1"):
	t = int(time.time()) if t is None else t
	return f"t={t},{key}=" + hmac.new(secret.encode(), f"{t}.".encode() + raw, hashlib.sha256).hexdigest()


def event(eid="evt_1", kind="hold.applied"):
	return json.dumps({"event_id": eid, "type": kind, "contract_version": "1.0.1", "data": {"hold_id": "h1"}}).encode()


class NetavoWebhook(HooksBase):
	def setUp(self):
		super().setUp()
		path = self.tmp / "tenants/alpha.yaml"
		path.write_text(path.read_text() + "netavo:\n  connection_id: conn_alpha\n")
		(self.tmp / "secrets/netavo").mkdir()
		(self.tmp / "secrets/netavo/conn_alpha.secret").write_text(SECRET)

	def post(self, raw, header=None, cid="conn_alpha", extra=None):
		return self.public.post(f"/netavo/webhook/{cid}", data=raw, headers={"X-Netavo-Signature": header if header is not None else sign(raw), "Content-Type": "application/json", **(extra or {})})

	def test_a_good_event_is_stored_and_forwarded_to_its_tenant_signed_with_the_sites_token(self):
		raw = event()
		self.assertEqual(self.post(raw).status_code, 200)
		url, data, headers = self.site.posts[0]
		self.assertTrue(url.endswith(netavo.SITE_PATH))
		self.assertEqual((data, headers["Host"], headers["X-Estavo-Event"]), (raw, "alpha.example.com", "evt_1"))
		want = hmac.new(b"alpha-token-123", f"{headers['X-Estavo-Timestamp']}.netavo.".encode() + raw, hashlib.sha256).hexdigest()
		self.assertEqual(headers["X-Estavo-Signature"], want)
		self.assertEqual(self.h.ledger.query("select forwarded from netavo_events")[0]["forwarded"], 1)

	def test_the_paystack_ip_allowlist_does_not_apply_here_only_the_signature_does(self):
		"""Design 7: NETAVO's addresses are not Paystack's. A signed event from any source is taken; a bad signature is refused from any source, Paystack's own addresses included."""
		paystack_ip = self.h.cfg.webhook_ips[0]
		for n, remote in enumerate(("203.0.113.9", paystack_ip)):
			raw = event(f"evt_ip_{n}")
			r = self.public.post("/netavo/webhook/conn_alpha", data=raw, headers={"X-Netavo-Signature": sign(raw), "Content-Type": "application/json"}, environ_overrides={"REMOTE_ADDR": remote})
			self.assertEqual(r.status_code, 200, remote)
		raw = event("evt_ip_bad")
		r = self.public.post("/netavo/webhook/conn_alpha", data=raw, headers={"X-Netavo-Signature": sign(raw, secret="wrong"), "Content-Type": "application/json"}, environ_overrides={"REMOTE_ADDR": paystack_ip})
		self.assertEqual(r.status_code, 404)
		self.assertEqual(self.h.ledger.query("select count(*) n from netavo_events")[0]["n"], 2)

	def test_an_unknown_connection_gets_the_bare_404(self):
		self.assertEqual(self.post(event(), cid="conn_nobody").status_code, 404)
		self.assertEqual(self.post(event(), cid="..").status_code, 404)
		self.assertEqual(self.site.posts, [])

	def test_a_bad_signature_or_a_stale_timestamp_is_refused_and_nothing_forwarded(self):
		raw = event()
		self.assertEqual(self.post(raw, sign(raw, secret="wrong")).status_code, 404)
		self.assertEqual(self.post(raw, sign(raw, t=int(time.time()) - 400)).status_code, 404)
		self.assertEqual(self.post(raw, "garbage").status_code, 404)
		self.assertEqual(self.post(raw, sign(raw) + "0").status_code, 404)  # a changed signature
		self.assertEqual(self.post(raw + b" ", sign(raw)).status_code, 404)  # a changed body
		self.assertEqual(self.site.posts, [])
		self.assertEqual(self.h.ledger.query("select count(*) n from netavo_events")[0]["n"], 0)

	def test_five_refusals_in_an_hour_raise_one_alert(self):
		for _ in range(7):
			self.post(event(), sign(event(), secret="wrong"))
		alerts = [a for a in self.h.ledger.open_alerts() if a["kind"] == "netavo webhook refused"]
		self.assertEqual(len(alerts), 1)
		self.assertEqual(alerts[0]["tenant"], "alpha")

	def test_during_a_rotation_either_secret_is_accepted_and_after_it_only_the_new_one(self):
		(self.tmp / "secrets/netavo/conn_alpha.previous").write_text(OLD)
		raw = event("e_old")
		self.assertEqual(self.post(raw, sign(raw, OLD)).status_code, 200)
		raw = event("e_dual")  # NETAVO signs with both during the overlap: v1 new, v1old old
		both = sign(raw, SECRET) + "," + sign(raw, OLD, key="v1old").split(",", 1)[1]
		self.assertEqual(self.post(raw, both).status_code, 200)
		(self.tmp / "secrets/netavo/conn_alpha.previous").unlink()
		raw = event("e_late")
		self.assertEqual(self.post(raw, sign(raw, OLD)).status_code, 404)

	def test_the_same_event_id_is_acknowledged_but_acted_on_once(self):
		raw = event("evt_dup")
		self.assertEqual(self.post(raw).status_code, 200)
		self.assertEqual(self.post(raw, extra={"Netavo-Replay": "rp_1"}).status_code, 200)
		self.assertEqual(len(self.site.posts), 1)

	def test_a_failed_forward_is_kept_and_retried_until_the_site_answers(self):
		class Down:
			posts = []
			def post(self, url, data=None, timeout=None, headers=None):
				return FakeResponse(503, {})
		self.h.http = self.h.netavo.http = Down()
		self.assertEqual(self.post(event("evt_r")).status_code, 200)  # NETAVO is told 200: the event is ours now
		self.assertEqual(self.h.ledger.query("select forwarded, error from netavo_events")[0]["forwarded"], 0)
		self.h.http = self.h.netavo.http = self.site
		self.assertEqual(self.h.netavo.retry_forwards(), 1)
		self.assertEqual(self.h.ledger.query("select forwarded from netavo_events")[0]["forwarded"], 1)

	def test_a_connection_two_tenants_claim_belongs_to_nobody(self):
		path = self.tmp / "tenants/beta.yaml"
		path.write_text(path.read_text() + "netavo:\n  connection_id: conn_alpha\n")
		self.assertEqual(self.post(event()).status_code, 404)

	def test_a_signed_body_that_is_not_an_event_is_refused(self):
		raw = b'{"hello": 1}'
		self.assertEqual(self.post(raw).status_code, 404)

	def test_events_are_not_rewritable_and_old_forwarded_ones_are_pruned_after_30_days(self):
		self.post(event("evt_p"))
		import sqlite3
		with self.assertRaises(sqlite3.DatabaseError):
			self.h.ledger._write("update netavo_events set raw = 'x'")
		self.h.ledger._write("update netavo_events set received_at = ?", (time.time() - 31 * 86400,))
		self.assertEqual(self.h.ledger.prune_netavo(), 1)


if __name__ == "__main__":
	unittest.main()
