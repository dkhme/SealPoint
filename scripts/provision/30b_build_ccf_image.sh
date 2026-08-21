#!/usr/bin/env bash
# SealPoint testbed, step 30b: build the CCF container image on an anchor VM.
#
# WHY A CONTAINER, AND WHY BUILD IT RATHER THAN PULL ONE
# -----------------------------------------------------
# CCF 7.x publishes an Azure Linux RPM and there is no Azure Linux image on
# Google Cloud, so the ledger service runs in a container on an Ubuntu host.
# The host needs a container runtime, not a matching distribution.
#
# CCF publishes no container image later than 5.0.0-rc0, which is a release
# candidate of an already end-of-support major (6.0 reaches end of support on
# 2026-08-21). Building from the 7.0.10 RPM was preferred over running that.
#
# The base image is pinned by DIGEST, and it is the same digest CCF's own
# release reproduce.json names as its build container, so this is reproducible
# rather than "whatever azurelinux:latest resolves to today". Note that
# azurelinux/base/core has no `latest` tag at all.
#
# The image also carries the `ccf` Python package, which is what performs
# receipt verification (ccf.receipt), and `requests`, which the client
# transport needs.
#
# Run this on each anchor VM after installing a container runtime:
#     sudo apt-get install -y docker.io && sudo systemctl enable --now docker
set -euo pipefail

CCF_VERSION="${CCF_VERSION:-7.0.10}"
RPM="ccf_devel_${CCF_VERSION}_x86_64.rpm"
BASE="mcr.microsoft.com/azurelinux/base/core@sha256:4d0522bb656cfe2bc567c254bb87c2b086a002db6cba51f71870eb5c6630195c"
TAG="${TAG:-sealpoint/ccf:${CCF_VERSION}}"

cd "$HOME"
if [ ! -f "$RPM" ]; then
  echo "=== fetching $RPM ==="
  curl -sLO "https://github.com/microsoft/CCF/releases/download/ccf-${CCF_VERSION}/${RPM}"
fi
ls -la "$RPM"

mkdir -p "$HOME/ccfimg"
cd "$HOME/ccfimg"
cp "$HOME/$RPM" .

cat > Dockerfile <<DOCKER
FROM ${BASE}
COPY ${RPM} /tmp/ccf.rpm
RUN tdnf install -y /tmp/ccf.rpm python3 python3-pip openssl curl jq \\
    && tdnf clean all && rm -f /tmp/ccf.rpm
RUN pip3 install --no-cache-dir "ccf==${CCF_VERSION}" requests
ENV PATH=/opt/ccf/bin:\$PATH
WORKDIR /work
DOCKER

echo "=== building ${TAG} ==="
sudo docker build -q -t "${TAG}" .

echo "=== what the image provides ==="
sudo docker run --rm "${TAG}" bash -lc '
  echo "  js_generic:      $(test -x /opt/ccf/bin/js_generic && echo present)"
  echo "  keygenerator.sh: $(test -x /opt/ccf/bin/keygenerator.sh && echo present)"
  echo "  constitution:    $(ls /opt/ccf/bin/*.js 2>/dev/null | wc -l) files"
  echo "  ccf_cose_sign1:  $(command -v ccf_cose_sign1)"
  python3 -c "import ccf.receipt, requests; print(\"  python ccf + requests: OK\")"
'
echo "=== ${TAG} ready ==="
