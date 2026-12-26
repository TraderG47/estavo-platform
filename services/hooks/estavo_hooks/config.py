"""Where estavo-hooks reads its configuration. Nothing here is printed; secrets are read from files only when used."""

import dataclasses
import ipaddress
import os
import pathlib

import yaml

PAYSTACK_WEBHOOK_IPS = ("52.31.139.75", "52.49.173.169", "52.214.14.220")  # spec 4.1
ENVIRONMENTS = ("test", "live")  # spec 6, phase 3b: kept apart everywhere
KEY_PREFIXES = {"test": ("sk_test_", "rk_test_"), "live": ("sk_live_", "rk_live_")}
LEGACY_KEY_FILE = "paystack_secret_key"  # phase 3's single file: read as the test key until `ops/tenant.py paystack-key migrate`


def parse_key_file(text: str) -> str:
	"""A key file holds PAYSTACK_SECRET_KEY=<key> (or just the key on one line); comments and blank lines are ignored."""
	for line in text.splitlines():
		line = line.strip()
		if not line or line.startswith("#"):
			continue
		if "=" in line:
			name, _, value = line.partition("=")
			if name.strip().removeprefix("export ").strip() == "PAYSTACK_SECRET_KEY":
				return value.strip().strip("'\"")
			continue
		return line
	return ""


def key_kind(key: str) -> str:
	"""test, live or unknown, from the key's prefix."""
	return next((env for env, prefixes in KEY_PREFIXES.items() if key.startswith(prefixes)), "unknown")



@dataclasses.dataclass
class Config:
	tenants_dir: pathlib.Path
	licences_dir: pathlib.Path
	secrets_dir: pathlib.Path
	data_dir: pathlib.Path
	frontend: str                      # http://host:port of the sites' frontend on the estavo network
	trusted_proxies: tuple = ()        # NPM's address(es): only from these is CF-Connecting-IP read (decision 4)
	webhook_ips: tuple = PAYSTACK_WEBHOOK_IPS
	dva_enabled: bool = False          # bank transfer by DVA, off until Paystack confirms BVN is not needed (spec 6)
	bench: str = "billing-main"
	paystack_base: str = "https://api.paystack.co"
	public_url: str = "https://hooks.flexsourceltd.com"  # where Paystack reaches us (through Cloudflare and NPM)
	console_site: str = "master.admin.flexsource.internal"  # the one site whose credential may read the console views

	@classmethod
	def from_env(cls, env=os.environ) -> "Config":
		def path(name, default):
			return pathlib.Path(env.get(name, default))

		proxies = tuple(p.strip() for p in env.get("HOOKS_TRUSTED_PROXIES", "").split(",") if p.strip())
		for p in proxies:
			ipaddress.ip_network(p, strict=False)  # fail at start on a typo
		return cls(
			tenants_dir=path("HOOKS_TENANTS_DIR", "/home/frappe/frappe-bench/apps/estate_ops/ops/tenants"),
			licences_dir=path("HOOKS_LICENCES_DIR", "/etc/estavo/licences"),
			secrets_dir=path("HOOKS_SECRETS_DIR", "/run/secrets/hooks"),
			data_dir=path("HOOKS_DATA_DIR", "/data"),
			frontend=env.get("HOOKS_FRONTEND", "http://frontend:8080"),
			trusted_proxies=proxies,
			dva_enabled=env.get("HOOKS_DVA_ENABLED", "0") == "1",
			bench=env.get("HOOKS_BENCH", "billing-main"),
			paystack_base=env.get("HOOKS_PAYSTACK_BASE", "https://api.paystack.co"),
			public_url=env.get("HOOKS_PUBLIC_URL", "https://hooks.flexsourceltd.com").rstrip("/"),
			console_site=env.get("HOOKS_CONSOLE_SITE", "master.admin.flexsource.internal"),
		)

	# -- secrets: read when needed, never logged ------------------------------------------------------------------
	def key_file(self, env: str):
		return self.secrets_dir / f"paystack-{env}.env"

	def _stored_key(self, env: str) -> str:
		if env not in ENVIRONMENTS:
			return ""
		p = self.key_file(env)
		if not p.exists() and env == "test":
			p = self.secrets_dir / LEGACY_KEY_FILE
		return parse_key_file(p.read_text()) if p.exists() else ""

	def key_status(self, env: str) -> str:
		"""ok, none (no key installed) or mismatch (the file holds the other environment's key: refused)."""
		key = self._stored_key(env)
		if not key:
			return "none"
		return "ok" if key_kind(key) == env else "mismatch"

	def paystack_key(self, env: str = "test") -> str:
		"""The environment's secret key, or "" when it is missing or of the wrong kind (sk_live_ is never a test key, and
		sk_test_ never a live key)."""
		key = self._stored_key(env)
		return key if key and key_kind(key) == env else ""

	def site_token(self, site: str) -> str:
		if not site or "/" in site or site.startswith("."):
			return ""
		p = self.secrets_dir / "sites" / f"{site}.token"
		return p.read_text().strip() if p.exists() else ""

	@staticmethod
	def tenant_environment(tenant: dict) -> str:
		"""The tenant's Paystack environment: test (the default) or live (spec 6, phase 3b)."""
		return "live" if str((tenant.get("payments") or {}).get("environment") or "test").lower() == "live" else "test"

	def key_statuses(self) -> dict:
		return {env: self.key_status(env) for env in ENVIRONMENTS}


def load_tenants(cfg: Config) -> dict:
	"""The registry's tenants on this bench that take payments through Paystack: {short_code: tenant}."""
	out = {}
	for f in sorted(cfg.tenants_dir.glob("*.yaml")):
		t = yaml.safe_load(f.read_text()) or {}
		if t.get("bench") != cfg.bench or t.get("status") not in ("active", None):
			continue
		if (t.get("payments") or {}).get("provider") != "paystack":
			continue
		out[t["short_code"]] = t
	return out
