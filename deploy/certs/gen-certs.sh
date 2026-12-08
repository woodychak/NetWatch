#!/bin/sh
# NetWatch dev PKI bootstrap (runs in the certs-init container).
# Idempotent: existing files are kept. Development use only.
set -eu
OUT=${CERT_DIR:-/certs}
APP_UID=${APP_UID:-10001}
mkdir -p "$OUT"
cd "$OUT"

if [ ! -f ca.key ]; then
  echo "[certs] generating internal CA"
  openssl ecparam -name prime256v1 -genkey -noout -out ca.key
  openssl req -x509 -new -key ca.key -sha256 -days 3650 \
    -subj "/O=NetWatch Dev/CN=NetWatch Dev Internal CA" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -out ca.crt
fi

issue() { # name cn san
  name=$1; cn=$2; san=$3
  if [ -f "$name.crt" ]; then return; fi
  echo "[certs] issuing $name ($san)"
  openssl ecparam -name prime256v1 -genkey -noout -out "$name.key"
  openssl req -new -key "$name.key" -subj "/O=NetWatch Dev/CN=$cn" -out "$name.csr"
  printf "subjectAltName=%s\nextendedKeyUsage=serverAuth\nkeyUsage=critical,digitalSignature,keyEncipherment\nbasicConstraints=CA:FALSE\n" "$san" > "$name.ext"
  openssl x509 -req -in "$name.csr" -CA ca.crt -CAkey ca.key -CAcreateserial \
    -days 825 -sha256 -extfile "$name.ext" -out "$name.crt"
  rm -f "$name.csr" "$name.ext"
}

# nginx: UI/API + agent mTLS endpoint
issue server web "DNS:web,DNS:localhost,DNS:central.netwatch.test,IP:127.0.0.1"
# collectors: syslog over TLS (6514)
issue syslog collector "DNS:collector-hk,DNS:collector-sg,DNS:collector,DNS:localhost,IP:127.0.0.1"

chown -R "$APP_UID:$APP_UID" "$OUT"
chmod 600 ca.key
chmod 644 ca.crt server.crt syslog.crt server.key syslog.key
echo "[certs] ready in $OUT"
ls -l "$OUT"
