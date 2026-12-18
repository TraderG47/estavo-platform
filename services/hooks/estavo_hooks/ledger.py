"""The platform ledger (spec 4.1): estavo-hooks' own append-only store, never a tenant site. Raw events, both shares of
every payment, the subaccount and DVA maps. Rows are only ever inserted; triggers refuse UPDATE and DELETE except the
forwarding state of an event."""

import json
import sqlite3
import threading
import time

SCHEMA = """
create table if not exists events (
	id integer primary key, received_at real not null, ip text, valid integer not null, reason text,
	event text, reference text, tenant text, raw text, forwarded integer not null default 0, forward_error text);
create table if not exists shares (
	reference text primary key, tenant text not null, txn_id text, currency text, amount integer not null,
	paystack_fee integer not null, flexsource_share integer not null, estate_share integer not null,
	subaccount text, paid_at text, recorded_at real not null);
create table if not exists subaccounts (
	id integer primary key, tenant text not null, code text not null, verified integer not null, at real not null, by text);
create table if not exists dvas (
	account_number text primary key, tenant text not null, customer_code text, customer text, bank text, at real not null);
create table if not exists refunds (
	id integer primary key, tenant text not null, reference text not null, amount integer, status text, at real not null, by text);
create table if not exists wa_events (
	id integer primary key, received_at real not null, ip text, valid integer not null, reason text, raw text,
	signature text, tenants text, platform text, dropped text);
create table if not exists wa_forwards (
	event integer not null, tenant text not null, forwarded integer not null default 0, error text, at real,
	primary key (event, tenant));
create trigger if not exists wa_events_no_update before update on wa_events begin select raise(abort, 'append-only'); end;
create trigger if not exists wa_events_no_delete before delete on wa_events begin select raise(abort, 'append-only'); end;
create trigger if not exists wa_forwards_no_delete before delete on wa_forwards begin select raise(abort, 'append-only'); end;
create trigger if not exists shares_no_update before update on shares begin select raise(abort, 'append-only'); end;
create trigger if not exists shares_no_delete before delete on shares begin select raise(abort, 'append-only'); end;
create trigger if not exists subaccounts_no_update before update on subaccounts begin select raise(abort, 'append-only'); end;
create trigger if not exists subaccounts_no_delete before delete on subaccounts begin select raise(abort, 'append-only'); end;
create trigger if not exists dvas_no_update before update on dvas begin select raise(abort, 'append-only'); end;
create trigger if not exists dvas_no_delete before delete on dvas begin select raise(abort, 'append-only'); end;
create trigger if not exists refunds_no_delete before delete on refunds begin select raise(abort, 'append-only'); end;
create trigger if not exists events_no_delete before delete on events begin select raise(abort, 'append-only'); end;
create trigger if not exists events_only_forwarding before update on events
	when new.raw is not old.raw or new.valid is not old.valid or new.reference is not old.reference or new.tenant is not old.tenant
	begin select raise(abort, 'append-only'); end;
"""


class Ledger:
	def __init__(self, path):
		self.path = str(path)
		self._lock = threading.Lock()
		with self._conn() as c:
			c.executescript(SCHEMA)

	def _conn(self):
		c = sqlite3.connect(self.path, timeout=30, isolation_level=None)
		c.row_factory = sqlite3.Row
		c.execute("pragma journal_mode=wal")
		c.execute("pragma synchronous=normal")  # WAL + normal: durable at checkpoints, far fewer fsyncs on a busy disk
		return c

	def _write(self, sql, args=()):
		with self._lock, self._conn() as c:
			return c.execute(sql, args).lastrowid

	def query(self, sql, args=()):
		with self._conn() as c:
			return [dict(r) for r in c.execute(sql, args).fetchall()]

	# -- events ---------------------------------------------------------------------------------------------------
	def add_event(self, *, ip, valid, reason="", event="", reference="", tenant="", raw=None) -> int:
		return self._write("insert into events (received_at, ip, valid, reason, event, reference, tenant, raw) values (?,?,?,?,?,?,?,?)",
		                   (time.time(), ip, int(valid), reason, event, reference, tenant, raw))

	def mark_forwarded(self, event_id: int, ok: bool, error: str = ""):
		self._write("update events set forwarded = ?, forward_error = ? where id = ?", (1 if ok else 0, error[:300], event_id))

	def pending_forwards(self, limit=100):
		return self.query("select * from events where valid = 1 and tenant != '' and forwarded = 0 order by id limit ?", (limit,))

	def unrouted(self, limit=100):
		return self.query("select id, received_at, event, reference, reason from events where valid = 1 and tenant = '' order by id desc limit ?", (limit,))

	# -- WhatsApp events (spec 5) ------------------------------------------------------------------------------------
	def add_wa_event(self, *, ip, valid, reason="", raw=None, signature="", tenants=(), platform=(), dropped=()) -> int:
		with self._lock, self._conn() as c:
			c.execute("begin")
			event = c.execute("insert into wa_events (received_at, ip, valid, reason, raw, signature, tenants, platform, dropped) "
				"values (?,?,?,?,?,?,?,?,?)", (time.time(), ip, int(valid), reason, raw, signature, dumps(list(tenants)),
				dumps(list(platform)), dumps(list(dropped)))).lastrowid
			for tid in tenants:
				c.execute("insert into wa_forwards (event, tenant) values (?, ?)", (event, tid))
			c.execute("commit")
			return event

	def mark_wa_forwarded(self, event: int, tenant: str, ok: bool, error: str = ""):
		self._write("update wa_forwards set forwarded = ?, error = ?, at = ? where event = ? and tenant = ?",
			(1 if ok else 0, error[:300], time.time(), event, tenant))

	def pending_wa_forwards(self, limit=100):
		return self.query("select f.event, f.tenant, e.raw, e.signature from wa_forwards f join wa_events e on e.id = f.event "
			"where f.forwarded = 0 order by f.event limit ?", (limit,))

	# -- shares ---------------------------------------------------------------------------------------------------
	def record_shares(self, tenant: str, data: dict) -> dict | None:
		"""Both shares of a successful transaction, from Paystack's fees_split (or, without a split, all to the estate).
		Recorded once per reference."""
		ref = str(data.get("reference") or "")
		if not ref or str(data.get("status") or "").lower() != "success":
			return None
		if self.query("select 1 from shares where reference = ?", (ref,)):
			return self.share(ref)
		amount = int(data.get("amount") or 0)
		fee = int(data.get("fees") or 0)
		split = data.get("fees_split") if isinstance(data.get("fees_split"), dict) else None
		if split:
			flex = int(split.get("integration") or 0)
			estate = int(split.get("subaccount") or 0)
			fee = int(split.get("paystack") if split.get("paystack") is not None else fee)
		elif isinstance(data.get("metadata"), dict) and data["metadata"].get("fee_only"):
			flex, estate = amount - fee, 0  # 9.3: a fee-only payment taken without a subaccount is all Flexsource's
		else:
			flex, estate = 0, amount - fee
		sub = data.get("subaccount") if isinstance(data.get("subaccount"), dict) else {}
		self._write("insert into shares values (?,?,?,?,?,?,?,?,?,?,?)",
		            (ref, tenant, str(data.get("id") or ""), str(data.get("currency") or ""), amount, fee, flex, estate,
		             sub.get("subaccount_code") or "", str(data.get("paid_at") or ""), time.time()))
		return self.share(ref)

	def share(self, reference: str) -> dict | None:
		rows = self.query("select * from shares where reference = ?", (reference,))
		return rows[0] if rows else None

	def totals(self, tenant: str | None = None, since: float = 0) -> dict:
		where, args = "where recorded_at >= ?", [since]
		if tenant:
			where += " and tenant = ?"
			args.append(tenant)
		r = self.query(f"""select count(*) n, coalesce(sum(amount),0) gross, coalesce(sum(paystack_fee),0) paystack,
			coalesce(sum(flexsource_share),0) flexsource, coalesce(sum(estate_share),0) estate from shares {where}""", args)[0]
		return r

	# -- subaccounts and DVAs -------------------------------------------------------------------------------------
	def set_subaccount(self, tenant: str, code: str, verified: bool, by: str = ""):
		self._write("insert into subaccounts (tenant, code, verified, at, by) values (?,?,?,?,?)", (tenant, code, int(verified), time.time(), by))

	def subaccount(self, tenant: str) -> dict | None:
		rows = self.query("select * from subaccounts where tenant = ? order by id desc limit 1", (tenant,))
		return rows[0] if rows else None

	def add_dva(self, account_number: str, tenant: str, customer_code: str, customer: str, bank: str):
		self._write("insert into dvas values (?,?,?,?,?,?)", (str(account_number), tenant, customer_code, customer, bank, time.time()))

	def dva(self, account_number: str) -> dict | None:
		rows = self.query("select * from dvas where account_number = ?", (str(account_number),))
		return rows[0] if rows else None

	def dva_by_customer(self, customer_code: str) -> dict | None:
		rows = self.query("select * from dvas where customer_code = ? limit 1", (customer_code,))
		return rows[0] if rows else None

	def add_refund(self, tenant, reference, amount, status, by=""):
		return self._write("insert into refunds (tenant, reference, amount, status, at, by) values (?,?,?,?,?,?)",
		                   (tenant, reference, amount, status, time.time(), by))


def dumps(obj) -> str:
	return json.dumps(obj, separators=(",", ":"), default=str)
