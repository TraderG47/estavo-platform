#!/bin/bash
# Local integration check of the two frontends' handling of the admin channel header (spec 4.3), in throwaway containers on a
# private docker network with a stub backend that reports the headers it receives. Touches nothing of the running stack.
#   ops/check_admin_nginx.sh [image]      (default estavo-platform:main)
set -uo pipefail
REPO=$(cd "$(dirname "$0")/.." && pwd)
IMAGE=${1:-estavo-platform:main}
W=$(mktemp -d); NET=estavo-admintest-$$; FAILS=0
cleanup() { docker rm -f $NET-stub $NET-admin $NET-public >/dev/null 2>&1; docker network rm $NET >/dev/null 2>&1; rm -rf "$W"; }
trap cleanup EXIT
ok() { echo "  ok    $1"; }; bad() { echo "  FAIL  $1"; FAILS=$((FAILS+1)); }

SECRET=test-channel-secret-0123456789abcdefghij
mkdir -p $W/generated $W/secret $W/tls
printf 'map $host $estavo_site {\n\tdefault "";\n\tdemo.admin.flexsource.internal\tdemo.site;\n}\n' > $W/generated/admin-site-map.conf
printf 'map $host $estavo_site {\n\tdefault "";\n\tdemo.example.com\tdemo.site;\n}\n' > $W/generated/site-map.conf
printf 'proxy_set_header X-Estavo-Channel "%s";\n' "$SECRET" > $W/secret/channel.conf
openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -keyout $W/tls/admin.key -out $W/tls/admin.crt -days 2 \
	-subj "/CN=*.admin.flexsource.internal" -addext "subjectAltName=DNS:*.admin.flexsource.internal" >/dev/null 2>&1
cat > $W/stub.py <<'PY'
import json, http.server
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({k.lower(): v for k, v in self.headers.items()}).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    do_POST = do_GET
    def log_message(self, *a): pass
http.server.ThreadingHTTPServer(("0.0.0.0", 8000), H).serve_forever()
PY
chmod -R a+rX $W
docker network create $NET >/dev/null
docker run -d --name $NET-stub --network $NET -v $W/stub.py:/stub.py:ro --entrypoint python "$IMAGE" /stub.py >/dev/null
ENVS=(-e BACKEND=$NET-stub:8000 -e SOCKETIO=$NET-stub:8000 -e 'FRAPPE_SITE_NAME_HEADER=$estavo_site' -e UPSTREAM_REAL_IP_ADDRESS=127.0.0.1
      -e UPSTREAM_REAL_IP_HEADER=X-Forwarded-For -e UPSTREAM_REAL_IP_RECURSIVE=off -e PROXY_READ_TIMEOUT=30 -e CLIENT_MAX_BODY_SIZE=5m)
docker run -d --name $NET-admin --network $NET "${ENVS[@]}" -e NGINX_LISTEN_PORT=8443 \
	-v $REPO/ops/stack/nginx/frappe-admin.conf.template:/templates/nginx/frappe.conf.template:ro -v $W/generated:/etc/nginx/estavo:ro \
	-v $W/secret:/etc/nginx/estavo-secret:ro -v $W/tls:/etc/nginx/tls:ro "$IMAGE" nginx-entrypoint.sh >/dev/null
docker run -d --name $NET-public --network $NET "${ENVS[@]}" -e NGINX_LISTEN_PORT=8080 \
	-v $REPO/ops/stack/nginx/frappe.conf.template:/templates/nginx/frappe.conf.template:ro -v $W/generated:/etc/nginx/estavo:ro "$IMAGE" nginx-entrypoint.sh >/dev/null
sleep 6
for c in admin public; do docker ps --format '{{.Names}}' | grep -q "$NET-$c" || { echo "the $c frontend did not start:"; docker logs $NET-$c 2>&1 | tail -5; exit 1; }; done

# a client in the same network; prints "status|json"
req() {  # req <container> <scheme> <port> <host> [header...]
	local c=$1 scheme=$2 port=$3 host=$4; shift 4
	docker run --rm --network $NET --entrypoint python "$IMAGE" -c '
import sys, ssl, json, http.client
c, scheme, port, host, *hdr = sys.argv[1:]
h = dict(x.split("=", 1) for x in hdr); h["Host"] = host
conn = (http.client.HTTPSConnection(c, int(port), context=ssl._create_unverified_context()) if scheme == "https" else http.client.HTTPConnection(c, int(port)))
conn.request("GET", "/api/method/ping", headers=h); r = conn.getresponse(); print(r.status, "|", r.read().decode()[:2000].replace("\n", " "))
' "$c" "$scheme" "$port" "$host" "$@" 2>&1 | tail -1
}
field() { python3 -c "import sys,json; d=json.loads(sys.argv[1].split('|',1)[1]); print(d.get(sys.argv[2],'<none>'))" "$1" "$2" 2>/dev/null || echo "<error>"; }

echo "== admin frontend"
r=$(req $NET-admin https 8443 demo.admin.flexsource.internal); [ "${r%% *}" = 200 ] && ok "an admin hostname is served over TLS" || bad "admin host: $r"
[ "$(field "$r" x-estavo-channel)" = "$SECRET" ] && ok "the backend receives the secret channel header" || bad "channel header: $(field "$r" x-estavo-channel)"
r=$(req $NET-admin https 8443 demo.admin.flexsource.internal "X-Estavo-Channel=forged-by-a-client")
[ "$(field "$r" x-estavo-channel)" = "$SECRET" ] && ok "a client's own channel header is replaced by the secret" || bad "forged header got through: $(field "$r" x-estavo-channel)"
r2=$(req $NET-admin https 8443 demo.admin.flexsource.internal:8443)
[ "${r2%% *}" = 200 ] && [ "$(field "$r2" host)" = "demo.admin.flexsource.internal:8443" ] && ok "the backend sees the Host with its port (absolute URLs keep it)" || bad "host the backend saw: $(field "$r2" host) ($r2)"
[ "$(field "$r" x-forwarded-proto)" = "https" ] && ok "the backend is told the request is https" || bad "x-forwarded-proto: $(field "$r" x-forwarded-proto)"
r=$(req $NET-admin https 8443 demo.example.com); [ "${r%% *}" = 404 ] && ok "a public name on the admin frontend is a 404" || bad "public name on admin: $r"
r=$(req $NET-admin https 8443 unknown.admin.flexsource.internal); [ "${r%% *}" = 404 ] && ok "an unknown admin name is a 404" || bad "unknown admin name: $r"
r=$(req $NET-admin http 8443 demo.admin.flexsource.internal); [ "${r%% *}" != 200 ] && ok "plain HTTP on the admin port is refused" || bad "plain http accepted: $r"

echo "== public frontend"
r=$(req $NET-public http 8080 demo.example.com); [ "${r%% *}" = 200 ] && ok "a public hostname is served" || bad "public host: $r"
[ "$(field "$r" x-estavo-channel)" = "<none>" ] && ok "no channel header reaches the backend" || bad "channel header present: $(field "$r" x-estavo-channel)"
r=$(req $NET-public http 8080 demo.example.com "X-Estavo-Channel=$SECRET")
[ "$(field "$r" x-estavo-channel)" = "<none>" ] && ok "a client sending the real secret on the public path is stripped" || bad "channel header got through the public frontend"
r=$(req $NET-public http 8080 demo.admin.flexsource.internal); [ "${r%% *}" = 404 ] && ok "an admin name on the public frontend is a 404" || bad "admin name on public: $r"

[ $FAILS -eq 0 ] && echo "ALL CHECKS PASSED" || { echo "$FAILS CHECK(S) FAILED"; exit 1; }
