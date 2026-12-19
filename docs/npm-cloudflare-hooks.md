# hooks.flexsourceltd.com: Cloudflare, NPM, Tailscale and the firewalls

Decision 4 (19 Dec, corrected the same day) and decision 4a are in spec 4.1, with the decision log in section 13. The model is the same as Kingsbay's.

## The path
Paystack → Cloudflare (proxied record) → NPM on the webcontrol VPS (public 46.62.238.49, terminates HTTPS) → Tailscale (WireGuard) → subnet router 10.100.56.1, which routes without SNAT → billing-main `10.100.56.12:8043`, the `hooks-public` container.

billing-main sees NPM as **100.67.133.46**, NPM's own Tailscale address. This was confirmed on 19 Dec by a tagged request through Cloudflare and NPM, and it is `ESTAVO_NPM_ADDRESS` in `~/estavo-stack/.env`.

## Why CF-Connecting-IP is trusted
The webcontrol VPS firewall admits **only Cloudflare's IP ranges** to NPM. So every request NPM forwards came through Cloudflare, and Cloudflare always sets `CF-Connecting-IP` to the real client. estavo-hooks judges a Paystack webhook like this:
1. The TCP peer is `ESTAVO_NPM_ADDRESS`, so the source is `CF-Connecting-IP`. If that header is missing, the source is NPM's own address. From any other peer, the source is that peer, and headers are ignored. `X-Real-IP` is never read.
2. The source is one of Paystack's webhook IPs: 52.31.139.75, 52.49.173.169, 52.214.14.220.
3. The `x-paystack-signature` HMAC is valid.

Failing any check gets a 404.

**This trust depends on the VPS firewall.** If it ever admits anything besides Cloudflare to NPM, a client could set `CF-Connecting-IP` itself. The signature check would still stop forged events.

## Settings as they stand (19 Dec)
- Cloudflare: `hooks` record **proxied**. Bot Fight Mode is off (Free plan), so no WAF or skip rule is needed. If the zone ever moves to a paid plan with bot protection, add a skip rule for `/paystack/webhook/test`, `/paystack/webhook/live` and `/whatsapp/webhook`.
- NPM proxy host `hooks.flexsourceltd.com`: `http://10.100.56.12:8043`, the wildcard certificate, Force SSL. No Advanced config and no access list.

## Yearly check: the VPS firewall's Cloudflare ranges
`ops/cloudflare_ranges.txt` is the reference list (Cloudflare's published ranges, fetched 19 Dec 2026). Run this at least once a year, and on any Cloudflare notice of a range change:
```bash
ops/cloudflare_ranges.py check      # exit 1 and the difference if Cloudflare's list changed
ops/cloudflare_ranges.py refresh    # rewrite the reference file; commit it
```
Then bring the webcontrol VPS firewall in line with the file. estavo-hooks itself doesn't use the list, so it needs no redeploy.

## billing-main: no DOCKER-USER rule (Gabriel, 19 Dec)
A host-level rule limiting 8042–8043 to NPM's address was drafted and **not applied**: the 10.100.56.0/24 subnet is behind the gateway firewall at 10.100.56.1, which admits only what Gabriel allows. The same firewall admits NPM (100.67.133.46) to 8042–8043 only, never to the admin port 8044 (spec 4.3).

If NPM's Tailscale address ever changes, for example after the node is re-registered, update `ESTAVO_NPM_ADDRESS` and the gateway firewall's rule. Otherwise every webhook and tenant site stops answering through NPM.
