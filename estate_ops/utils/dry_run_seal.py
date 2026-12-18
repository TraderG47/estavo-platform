"""The process-wide guarantees of the Message dry run. `seal()` is irreversible, so it is only ever called in the dry run's
own short-lived process (utils/message_dry_run.py main), never in a web worker or a background worker:

  * database: no statement that commits, starts or ends a transaction, or changes the schema can run; writes to tables that
    cannot be rolled back (MyISAM: Error Log and others) are dropped;
  * Redis (cache and job queues): reads only; writes, deletes, publishes and pipelines are dropped;
  * network: no new socket connection except to this site's own Redis servers (so no Meta, Paystack, estavo-hooks, SMTP or R2 call);
  * files: nothing under the sites folder can be written, renamed or removed (logs excepted);
  * no program can be started;
  * background jobs are recorded, never queued; errors are collected, never written to the Error Log;
  * the retention and archive functions raise if anything reaches them.
Anything blocked is listed in `blocked`, so the report can show it."""

import os
import re
import socket
import sys
import tempfile
from urllib.parse import urlparse

import frappe

blocked: list = []

READ_COMMANDS = {"GET", "MGET", "HGET", "HMGET", "HGETALL", "HKEYS", "HVALS", "HLEN", "HEXISTS", "EXISTS", "KEYS", "SCAN", "HSCAN", "SSCAN", "SMEMBERS",
	"SISMEMBER", "SCARD", "LRANGE", "LLEN", "LINDEX", "ZRANGE", "ZSCORE", "ZCARD", "TTL", "PTTL", "TYPE", "STRLEN", "PING", "INFO", "SELECT", "AUTH", "CLIENT"}
NEVER_SQL = re.compile(r"^\s*(commit|begin|start\s|lock\s|unlock\s|set\s+(session\s+|global\s+)?(@@)?autocommit|create\s|alter\s|drop\s|truncate\s|rename\s|rollback(?!\s+to\s))", re.I)
WRITE_SQL = re.compile(r"^\s*(insert|update|delete|replace)\b", re.I)


class Blocked(Exception):
	pass


def note(what: str):
	blocked.append(what[:200])


def refuse(what: str):
	note(what)
	raise Blocked(f"blocked in a dry run: {what}")


def _seal_database():
	rows = frappe.db.sql("select table_name from information_schema.tables where table_schema = database() and engine != 'InnoDB'")
	unsafe = re.compile("|".join(rf"`?\b{re.escape(r[0])}\b`?" for r in rows) or r"(?!)", re.I)
	real = frappe.db.execute_query

	def execute_query(query, values=None):
		text = str(query)
		if NEVER_SQL.match(text):
			refuse(f"database statement: {text.strip()[:60]}")
		if WRITE_SQL.match(text) and unsafe.search(text.split(" set ")[0][:200]):
			return None  # cannot be rolled back, so it is not written
		return real(query, values)

	frappe.db.execute_query = execute_query
	frappe.db.commit = lambda *a, **k: None


def _seal_redis():
	import redis
	from redis.client import Pipeline

	real = redis.Redis.execute_command

	def execute_command(self, *args, **options):
		name = str(args[0]).split()[0].upper() if args else ""
		if name in READ_COMMANDS:
			return real(self, *args, **options)
		return None

	def execute(self, *a, **k):
		self.reset()
		return []

	redis.Redis.execute_command = execute_command
	Pipeline.execute_command = lambda self, *a, **k: self
	Pipeline.execute = execute


def _seal_queue():
	from frappe.utils import background_jobs

	class FakeQueue:
		def __getattr__(self, name):
			def record(*args, **kwargs):
				note(f"background job not queued: {(kwargs.get('kwargs') or {}).get('method') or kwargs.get('job_id') or name}")

			return record

		count = 0

	background_jobs.get_queue = lambda *a, **k: FakeQueue()


def _seal_retention():
	from estate_ops.access import code_retention, guard_admin
	from estate_ops.retention import archive

	from estate_ops.announcements import service

	for module, names in ((service, ("archive_old",)), (code_retention, ("purge",)), (guard_admin, ("purge", "_export_then_delete")),
			(archive, ("upload_and_verify", "archive_purge", "flush"))):
		for name in names:
			setattr(module, name, lambda *a, _n=f"{module.__name__}.{name}", **k: refuse(f"retention/archive: {_n}"))


def _redis_addresses() -> set:
	allowed = set()
	for key in ("redis_cache", "redis_queue", "redis_socketio"):
		url = urlparse(frappe.conf.get(key) or "")
		if url.hostname:
			for info in socket.getaddrinfo(url.hostname, url.port or 6379):
				allowed.add((info[4][0], url.port or 6379))
	return allowed


def _audit_hook():
	sites = os.path.realpath(frappe.local.sites_path)
	redis_ok = _redis_addresses()
	temp = os.path.realpath(tempfile.gettempdir())

	def protected(path) -> bool:
		if not isinstance(path, (str, bytes, os.PathLike)):
			return False
		full = os.path.realpath(os.fsdecode(path))
		return full.startswith(sites + os.sep) and f"{os.sep}logs{os.sep}" not in full and not full.startswith(temp + os.sep)

	def hook(event, args):
		if event == "socket.connect":
			address = args[1]
			if not (isinstance(address, tuple) and (address[0], address[1]) in redis_ok):
				refuse(f"network connection to {address}")
		elif event == "open":
			path, mode, flags = args
			writing = (isinstance(mode, str) and any(c in mode for c in "wax+")) or (isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC))
			if writing and protected(path):
				refuse(f"file write: {path}")
		elif event in ("os.remove", "os.rename", "os.rmdir", "os.truncate", "shutil.rmtree"):
			if any(protected(a) for a in args[:2]):
				refuse(f"file removal or rename: {args[0]}")
		elif event in ("subprocess.Popen", "os.system", "os.exec", "os.posix_spawn", "os.spawn", "os.fork"):
			refuse(f"starting a program: {event}")

	sys.addaudithook(hook)


def seal():
	frappe.cache.ping()  # connect before new connections are refused
	_seal_database()
	_seal_queue()
	_seal_retention()
	_seal_redis()
	frappe.log_error = lambda *a, **k: note(f"job error: {k.get('title') or (a[0] if a else '')}")
	_audit_hook()
