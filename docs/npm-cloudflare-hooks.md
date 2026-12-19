# hooks.flexsourceltd.com: Cloudflare, NPM, the Tailscale path and the firewalls

Decision 4 (19 Dec, Gabriel): `hooks.flexsourceltd.com` stays **proxied (orange cloud)**. Decision 4a sets the path and its controls (option C). Both are in spec 4.1, with the decision log in section 13. Everything below is applied by hand by Gabriel. Nothing on billing-main changes it.

## The path
Paystack → Cloudflare → NPM (public 46.62.238.49, terminates HTTPS) → Tailscale (WireGuard) → subnet router and LAN firewall **10.100.56.1**, which does SNAT → billing-main `10.100.56.12:8043`, the `hooks-public` container.

billing-main runs no Tailscale, so it sees NPM's traffic as coming from **10.100.56.1**. Every tailnet device routed through that router shares that address, which is why the router itself has to tell NPM apart (option C).

## How estavo-hooks judges a Paystack webhook
1. The TCP peer is `ESTAVO_NPM_ADDRESS` (`.env`, passed in as `HOOKS_TRUSTED_PROXIES`). It is planned to be 10.100.56.1, set only after a tagged request through NPM is seen arriving from it.
2. NPM's `X-Real-IP`, the Cloudflare edge NPM received the request from, is inside Cloudflare's ranges (`services/hooks/estavo_hooks/cloudflare_ranges.txt`).
3. `CF-Connecting-IP` is one of Paystack's webhook IPs: 52.31.139.75, 52.49.173.169, 52.214.14.220.
4. The `x-paystack-signature` HMAC is valid.

Failing any check gets a 404. Until `ESTAVO_NPM_ADDRESS` is set, every webhook arriving through NPM fails check 1.

## NPM

### Which case are you in?
On the NPM host:
```bash
docker exec <npm-container> sh -c 'grep -Rn "real_ip_header\|set_real_ip_from" /etc/nginx/nginx.conf /etc/nginx/conf.d /data/nginx/custom 2>/dev/null'
```
- **Real-IP on**: `set_real_ip_from` lists Cloudflare's ranges and `real_ip_header` is `CF-Connecting-IP`, `X-Forwarded-For` or `X-Real-IP`. NPM's stock config is `real_ip_header X-Real-IP` with Cloudflare's ranges, and that counts as **on**. Cloudflare passes a client's own `X-Real-IP` header through, so a client can rewrite `$remote_addr`.
- **Real-IP off**: neither directive applies to Cloudflare's ranges.

`$realip_remote_addr` is always the real TCP peer, whether or not real-IP rewrote `$remote_addr`. So the config below is correct in both cases and is the recommended one.

### Config for both cases (recommended)
1. `/data/nginx/custom/http_top.conf`. This only defines a variable, so it restricts nothing on other hosts:
   ```nginx
   # ESTAVO hooks: is NPM's real TCP peer a Cloudflare edge? (www.cloudflare.com/ips; keep in step with cloudflare_ranges.txt)
   geo $realip_remote_addr $estavo_cf_edge {
       default 0;
       173.245.48.0/20 1;  103.21.244.0/22 1; 103.22.200.0/22 1; 103.31.4.0/22 1;
       141.101.64.0/18 1;  108.162.192.0/18 1; 190.93.240.0/20 1; 188.114.96.0/20 1;
       197.234.240.0/22 1; 198.41.128.0/17 1; 162.158.0.0/15 1;  104.16.0.0/13 1;
       104.24.0.0/14 1;    172.64.0.0/13 1;   131.0.72.0/22 1;
       2400:cb00::/32 1; 2606:4700::/32 1; 2803:f800::/32 1; 2405:b500::/32 1;
       2405:8100::/32 1; 2a06:98c0::/29 1; 2c0f:f248::/32 1;
   }
   ```
2. In the proxy host `hooks.flexsourceltd.com`:
   - **Details**: http, `10.100.56.12`, port `8043`. Leave "Access List" on Publicly Accessible: the `geo` check replaces it.
   - **SSL**: a certificate for `hooks.flexsourceltd.com`, with Force SSL.
   - **Advanced**. Defining `location /` makes NPM drop its default one, so these headers are not overridden by NPM's `proxy.conf`:
   ```nginx
   location / {
       if ($estavo_cf_edge = 0) { return 444; }               # only Cloudflare may use this host
       proxy_set_header Host              $host;
       proxy_set_header X-Real-IP         $realip_remote_addr;  # the edge; never a client-supplied value
       proxy_set_header CF-Connecting-IP  $http_cf_connecting_ip;
       proxy_set_header X-Forwarded-Proto $scheme;
       proxy_pass http://10.100.56.12:8043;
   }
   ```

### Real-IP definitely off, and no global file wanted
In the Advanced block above, replace the `if` line with one `allow <range>;` line per Cloudflare range, followed by `deny all;`. Also use `proxy_set_header X-Real-IP $remote_addr;`.

Don't use this form when real-IP is on: there `allow`/`deny` would check Paystack's address, not Cloudflare's.

## Cloudflare (zone flexsourceltd.com)
- DNS: a **`hooks` A record, proxied**, pointing at 46.62.238.49. On 19 Dec Cloudflare answers NXDOMAIN for `hooks` and `demo-estate`; only `rent-portal` exists.
- **WAF custom rule, action Skip**: skip Bot Fight Mode / Super Bot Fight Mode, managed challenges and the browser integrity check, when
  `http.host eq "hooks.flexsourceltd.com" and (http.request.uri.path eq "/paystack/webhook" or http.request.uri.path eq "/whatsapp/webhook")`.
  Paystack and Meta can't answer a challenge, so a challenged webhook is lost.

## Router and firewall 10.100.56.1 (option C)
Two rules on the router's forward path, matched **before** SNAT, on the traffic coming in from `tailscale0`:
1. Allow `<NPM's Tailscale 100.x>` → `10.100.56.12` tcp `8042-8043`.
2. Drop every other source arriving from `tailscale0` (100.64.0.0/10) → `10.100.56.12` tcp `8042-8043`.

## billing-main: DOCKER-USER (drafted; apply only when Gabriel says so)
Docker's published ports bypass ufw's INPUT rules, so the rule goes in Docker's `DOCKER-USER` chain. By the time it runs, Docker has already rewritten the destination, so the original address and port are matched through conntrack.

The rule covers only traffic that **arrives on `enp0s3`** for **10.100.56.12:8042–8043**. Unaffected:
- billing-main itself, such as `check_stack` and `curl`: local traffic never passes FORWARD;
- containers on the host's Docker networks: they come in on `br-*`/`docker0`, not `enp0s3`;
- every other port and service.

The traffic that remains allowed is from the router 10.100.56.1, which is NPM's path.

One-off, which is lost at reboot or when Docker restarts its chains:
```bash
sudo iptables -I DOCKER-USER -i enp0s3 -p tcp \
  -m conntrack --ctorigdst 10.100.56.12 --ctorigdstport 8042:8043 \
  ! -s 10.100.56.1 -j DROP
```

Persistent through ufw: add this block **at the end of `/etc/ufw/after.rules`**. It is a separate `*filter` section from the one ufw already has. Then run `sudo ufw reload`.
```
# ESTAVO (decision 4a): 8042/8043 on 10.100.56.12 only from the router 10.100.56.1 (NPM over Tailscale)
*filter
:DOCKER-USER - [0:0]
-A DOCKER-USER -i enp0s3 -p tcp -m conntrack --ctorigdst 10.100.56.12 --ctorigdstport 8042:8043 ! -s 10.100.56.1 -j DROP
-A DOCKER-USER -j RETURN
COMMIT
```
Declaring `:DOCKER-USER` flushes that chain when ufw loads. Docker itself only puts a `RETURN` there, but check first with `sudo iptables -S DOCKER-USER` that nothing else has been added.

To check: from another LAN host, `curl -m 5 http://10.100.56.12:8042/` should time out. From billing-main it still answers. Through NPM, it still answers.

To undo: `sudo iptables -D DOCKER-USER -i enp0s3 -p tcp -m conntrack --ctorigdst 10.100.56.12 --ctorigdstport 8042:8043 ! -s 10.100.56.1 -j DROP`, and remove the block from `after.rules`.

## Tailscale ACL (optional second layer under option C)
Tailscale ACLs only allow, and everything else is denied. Adding a rule for NPM restricts nothing while an allow-all rule exists, and deleting allow-all would cut the tailnet off.

The safe edit **replaces** allow-all with the same access minus billing-main's two ports. Tag the NPM node `tag:npm` first, then:
```jsonc
{
  "tagOwners": { "tag:npm": ["autogroup:admin"] },
  "grants": [
    // 1. what allow-all gave: every device to every device and to the internet (exit nodes)
    { "src": ["*"], "dst": ["autogroup:member", "autogroup:tagged", "autogroup:internet"], "ip": ["*"] },
    // 2. the 10.100.56.0/24 route, minus 10.100.56.12
    { "src": ["*"], "dst": ["10.100.56.0/29", "10.100.56.8/30", "10.100.56.13/32", "10.100.56.14/31",
                            "10.100.56.16/28", "10.100.56.32/27", "10.100.56.64/26", "10.100.56.128/25"], "ip": ["*"] },
    // 3. billing-main, every port except 8042-8043
    { "src": ["*"], "dst": ["10.100.56.12/32"], "ip": ["tcp:1-8041", "tcp:8044-65535", "udp:*", "icmp:*"] },
    // 4. only NPM reaches the ESTAVO sites and estavo-hooks
    { "src": ["tag:npm"], "dst": ["10.100.56.12/32"], "ip": ["tcp:8042-8043"] }
    // add the same "minus" treatment for any other subnet route you advertise; keep other existing rules
  ],
  "tests": [
    { "src": "tag:npm",          "accept": ["10.100.56.12:8042", "10.100.56.12:8043"] },
    { "src": "autogroup:member", "deny":   ["10.100.56.12:8042", "10.100.56.12:8043"], "accept": ["10.100.56.12:22"] }
  ]
}
```
The admin console runs the `tests` block when the policy is saved, and refuses the save if a test fails.

## Keeping Cloudflare's ranges current
- `ops/cloudflare_ranges.py check` exits 1 when Cloudflare's published list differs from the file.
- `ops/cloudflare_ranges.py refresh` rewrites the file. Then commit it, redeploy estavo-hooks, and update the `geo` block in NPM's `http_top.conf` to match.
