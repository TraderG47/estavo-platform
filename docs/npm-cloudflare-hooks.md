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

## billing-main: DOCKER-USER (proposed; apply only when Gabriel says so)
Docker's published ports bypass ufw's INPUT rules, so the rule goes in Docker's `DOCKER-USER` chain. By the time it runs, Docker has already rewritten the destination, so the original address and port are matched through conntrack.

The rule covers only traffic that arrives on `enp0s3` for **10.100.56.12:8042–8043** from anyone other than NPM. Unaffected:
- billing-main itself, such as `check_stack` and `curl`: local traffic never passes FORWARD;
- containers on the host's Docker networks: they arrive on `br-*`/`docker0`, not `enp0s3`;
- every other port and service.

One-off, which is lost at reboot or when Docker rebuilds its chains:
```bash
sudo iptables -I DOCKER-USER -i enp0s3 -p tcp \
  -m conntrack --ctorigdst 10.100.56.12 --ctorigdstport 8042:8043 \
  ! -s 100.67.133.46 -j DROP
```

Persistent through ufw: add this block **at the end of `/etc/ufw/after.rules`** (a separate `*filter` section), then run `sudo ufw reload`.
```
# ESTAVO (decision 4a): 8042/8043 on 10.100.56.12 only from NPM's Tailscale address
*filter
:DOCKER-USER - [0:0]
-A DOCKER-USER -i enp0s3 -p tcp -m conntrack --ctorigdst 10.100.56.12 --ctorigdstport 8042:8043 ! -s 100.67.133.46 -j DROP
-A DOCKER-USER -j RETURN
COMMIT
```
Declaring `:DOCKER-USER` flushes that chain when ufw loads. Docker itself only puts a `RETURN` there, but check first with `sudo iptables -S DOCKER-USER` that nothing else has been added.

To check: from another LAN host, `curl -m 5 http://10.100.56.12:8042/` should time out. From billing-main it still answers. `https://hooks.flexsourceltd.com/` still answers through NPM.

To undo: `sudo iptables -D DOCKER-USER -i enp0s3 -p tcp -m conntrack --ctorigdst 10.100.56.12 --ctorigdstport 8042:8043 ! -s 100.67.133.46 -j DROP`, and remove the block from `after.rules`.

If NPM's Tailscale address ever changes, for example after the node is re-registered, update both `ESTAVO_NPM_ADDRESS` and this rule. Otherwise every webhook and tenant site stops answering through NPM.
