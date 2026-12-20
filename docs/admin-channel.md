# The admin channel: set-up and use (spec 4.3)

Master and Flexsource operator access (Administrator, the Master user, any System Manager or ESTAVO Master) works **only** through a
private frontend on `10.100.56.12:8044`, never through NPM or Cloudflare. Estate staff and residents are unaffected.

## One-time set-up (in this order)
1. **Your firewall (10.100.56.1)**: your chosen hosts -> `10.100.56.12:8044/tcp`. NPM's 100.67.133.46 keeps 8042-8043 only. Hosts on
   the 10.100.56.0/24 segment reach the port without passing the firewall; the channel still needs TLS and the secret.
2. **Names**: on your resolver one line covers every tenant, `address=/admin.flexsource.internal/10.100.56.12`, or hosts lines on each
   admin machine (`ops/stack.sh admin-hosts` prints them). A tenant's admin name is `<tenant-id>.admin.flexsource.internal`
   (for example `demo-estate.admin.flexsource.internal`).
3. **The CA, on your Mac** (its key never goes to billing-main; keep a copy in your password manager):
   ```
   mkdir -p ~/.estavo/ca && chmod 700 ~/.estavo/ca && cd ~/.estavo/ca
   cat > ca.cnf <<'CNF'
   [req]
   distinguished_name = dn
   prompt = no
   x509_extensions = v3_ca
   [dn]
   O = Flexsource
   CN = Flexsource ESTAVO Admin CA
   [v3_ca]
   basicConstraints = critical, CA:TRUE, pathlen:0
   keyUsage = critical, keyCertSign, cRLSign
   subjectKeyIdentifier = hash
   nameConstraints = critical, permitted;DNS:admin.flexsource.internal
   CNF
   openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:P-256 -aes-256-cbc -out estavo-admin-ca.key
   chmod 600 estavo-admin-ca.key
   openssl req -x509 -new -key estavo-admin-ca.key -sha256 -days 3650 -config ca.cnf -out estavo-admin-ca.crt
   sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain estavo-admin-ca.crt
   ```
   (Firefox has its own store: set `security.enterprise_roots.enabled` to true in `about:config`.) The CA can only vouch for names under
   `admin.flexsource.internal`.
4. **Billing-main**: set `ESTAVO_ADMIN_BIND=10.100.56.12` in `~/estavo-stack/.env` (a wildcard address is refused), then:
   ```
   ops/stack.sh sync          # makes the channel secret and its nginx line, the admin site map
   ops/stack.sh admin-csr     # the TLS key stays here; prints the request and the signing command
   ```
   Copy `~/estavo-stack/admin.csr` to your Mac, sign it with the command the script printed (397 days), and put the resulting
   `admin.crt` in `~/estavo-stack/secrets/admin-tls/`.
5. **Start it**: `ops/stack.sh admin-up`. It refuses without the certificate or the bind address.
6. **Try it** from your Mac with the names resolving: `https://demo-estate.admin.flexsource.internal:8044/login` should load with no
   certificate warning.
7. **Turn the rules on**: `ops/stack.sh admin-enforce on`. It first checks the admin frontend answers for every active tenant and refuses
   otherwise. From then on: admin-only accounts and Master links work only on the admin channel (on the public path they get the same
   answer as an unknown user), and `ops/master.py` prints admin URLs. `ops/stack.sh admin-enforce off` undoes it at once.

## Renewing the certificate (yearly)
`ops/stack.sh admin-csr`, sign, replace `admin.crt`, `docker compose ... restart frontend-admin` (`ops/stack.sh --profile admin restart frontend-admin`).
The CA itself is valid 10 years.

## Checks
- `ops/check_admin_nginx.sh`: the nginx behaviour in throwaway containers (the secret header replaces a client's; the public frontend
  clears it; names; plain HTTP refused).
- `ops/check_stack.sh`: both channels on the real stack, including a forged header on the public path and a Master link on each.
