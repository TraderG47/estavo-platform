"""Where estavo-hooks reads its configuration. Nothing here is printed; secrets are read from files only when used."""

import dataclasses
import ipaddress
import os
import pathlib

import yaml

PAYSTACK_WEBHOOK_IPS = ("52.31.139.75", "52.49.173.169", "52.214.14.220")  # spec 4.1
CLOUDFLARE_RANGES_FILE = pathlib.Path(__file__).with_name("cloudflare_ranges.txt")


def parse_ranges(text: str) -> tuple:
	"""The networks of a ranges file: one per line, # comments and blank lines ignored. Raises ValueError on a bad line."""
	nets = []
	for line in text.splitlines():
		line = line.split("#", 1)[0].strip()
		if line:
			nets.append(str(ipaddress.ip_network(line, strict=True)))
	return tuple(nets)


def load_cloudflare_ranges(path=None) -> tuple:
	return parse_ranges(pathlib.Path(path or CLOUDFLARE_RANGES_FILE).read_text())


@dataclasses.dataclass
class Config:
	tenants_dir: pathlib.Path
	licences_dir: pathlib.Path
	secrets_dir: pathlib.Path
	data_dir: pathlib.Path
	frontend: str                      # http://host:port of the sites' frontend on the estavo network
	trusted_proxies: tuple = ()        # NPM's address(es): only from these are X-Real-IP and CF-Connecting-IP read
	cloudflare_ranges: tuple = dataclasses.field(default_factory=load_cloudflare_ranges)  # NPM's peer must be in these
	webhook_ips: tuple = PAYSTACK_WEBHOOK_IPS
	dva_enabled: bool = False          # bank transfer by DVA, off until Paystack confirms BVN is not needed (spec 6)
	bench: str = "billing-main"
	paystack_base: str = "https://api.paystack.co"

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
			cloudflare_ranges=load_cloudflare_ranges(env.get("HOOKS_CLOUDFLARE_RANGES_FILE") or None),
			dva_enabled=env.get("HOOKS_DVA_ENABLED", "0") == "1",
			bench=env.get("HOOKS_BENCH", "billing-main"),
			paystack_base=env.get("HOOKS_PAYSTACK_BASE", "https://api.paystack.co"),
		)

	# -- secrets: read when needed, never logged ------------------------------------------------------------------
	def paystack_key(self) -> str:
		p = self.secrets_dir / "paystack_secret_key"
		return p.read_text().strip() if p.exists() else ""

	def site_token(self, site: str) -> str:
		if not site or "/" in site or site.startswith("."):
			return ""
		p = self.secrets_dir / "sites" / f"{site}.token"
		return p.read_text().strip() if p.exists() else ""

	def key_mode(self) -> str:
		key = self.paystack_key()
		return "live" if key.startswith(("sk_live_", "rk_live_")) else "test" if key.startswith(("sk_test_", "rk_test_")) else "none"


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
