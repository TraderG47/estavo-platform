# hooks.flexsourceltd.com: Cloudflare and NPM settings

Decision 4 (19 Dec, Gabriel): `hooks.flexsourceltd.com` stays **proxied (orange cloud)**. Spec 4.1, decision log in section 13. These settings are made by hand in Cloudflare and NPM. Nothing on this host changes them.

## How a Paystack webhook is judged
Paystack → Cloudflare → NPM → estavo-hooks (10.100.56.12:8043, `hooks-public`).

estavo-hooks checks, in order:
1. The connection comes from NPM's address (`ESTAVO_NPM_ADDRESS` in `~/estavo-stack/.env`, passed in as `HOOKS_TRUSTED_PROXIES`).
2. NPM's `X-Real-IP`, NPM's own peer, is inside Cloudflare's ranges (`services/hooks/estavo_hooks/cloudflare_ranges.txt`).
3. `CF-Connecting-IP` is one of Paystack's webhook IPs: 52.31.139.75, 52.49.173.169, 52.214.14.220.
4. The `x-paystack-signature` HMAC is valid.

Failing any check gets a 404. A request that reached NPM without going through Cloudflare is judged by its real address, so a forged `CF-Connecting-IP` doesn't help it.

## NPM: proxy host `hooks.flexsourceltd.com`
- **Forward to** `http://10.100.56.12:8043`.
- **Custom Nginx configuration** (Advanced tab):
  ```nginx
  proxy_set_header X-Real-IP $remote_addr;   # NPM's own peer; overwrites any client copy
  ```
- **Access list**: allow Cloudflare's ranges only, the same list as `cloudflare_ranges.txt`,, and deny all others.
- **SSL**: Cloudflare origin certificate or Let's Encrypt; force SSL.

## Cloudflare (zone flexsourceltd.com)
- DNS: `hooks` record, **proxied** (orange cloud).
- **WAF custom rule, action Skip**: skip Bot Fight Mode / Super Bot Fight Mode, managed challenges and browser integrity checks, when
  `http.host eq "hooks.flexsourceltd.com" and (http.request.uri.path eq "/paystack/webhook" or http.request.uri.path eq "/whatsapp/webhook")`.
  Paystack and Meta can't answer a challenge, so a challenged webhook is lost.
- Don't cache these paths (POST bodies aren't cached anyway).

## Keeping Cloudflare's ranges current
- `ops/cloudflare_ranges.py check` exits 1 when Cloudflare's published list differs from the file.
- `ops/cloudflare_ranges.py refresh` rewrites the file. Then commit it, redeploy estavo-hooks, and update NPM's access list to match.
