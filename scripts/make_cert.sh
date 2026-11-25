#!/usr/bin/env bash
# Self-signed TLS certificate for serving Vestibule on your LAN, so phone browsers allow the camera.
# Usage: bash scripts/make_cert.sh 192.168.1.20   (this machine's LAN IP)
# Then:  python -m vestibule run --host 0.0.0.0 --port 8080 --tls-cert certs/cert.pem --tls-key certs/key.pem
# The phone will warn about the certificate once; accept it for this address only.
set -euo pipefail
ip="${1:?usage: make_cert.sh LAN_IP_OF_THIS_MACHINE}"
mkdir -p certs
openssl req -x509 -newkey rsa:2048 -nodes -days 825 -keyout certs/key.pem -out certs/cert.pem \
  -subj "/CN=vestibule" -addext "subjectAltName=IP:${ip},DNS:localhost" 2>/dev/null
chmod 600 certs/key.pem
echo "wrote certs/cert.pem and certs/key.pem for ${ip}"
