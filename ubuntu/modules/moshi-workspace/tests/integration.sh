#!/bin/bash
# Integration only on a disposable GitHub Actions runner. Use an isolated test
# interface to exercise the source-IP and SSH controls without a Tailscale account.
set -euo pipefail
[[ "$GITHUB_ACTIONS" = true && "$RUNNER_ENVIRONMENT" = github-hosted ]]
cd "$(dirname "$0")/.."
scratch=$(mktemp -d "$RUNNER_TEMP/moshi-workspace-test-XXXXXXXX")
export XDG_CONFIG_HOME="$scratch/config" XDG_STATE_HOME="$scratch/state"
export MOSHI_BUILD_TMPDIR="$scratch"
umask 077
log=$(mktemp /tmp/moshi-workspace-ci-XXXXXXXX.log)
exec > >(tee -a "$log") 2>&1
printf 'Starting test %s, log %s\n' "$(date -u +%FT%TZ)" "$log"
cleanup() {
    result=$?
    ./install.py stop >/dev/null 2>&1 || :
    sudo ip netns del test-moshi-phone || :
    sudo ip link del tailscale0 || :
    printf 'Completed %s, exit %s, elapsed %ss, log %s\n' "$(date -u +%FT%TZ)" "$result" "$SECONDS" "$log"
}
trap cleanup EXIT
sudo ip netns add test-moshi-phone
sudo ip link add tailscale0 type veth peer name test-phone0
sudo ip link set test-phone0 netns test-moshi-phone
sudo ip addr add 100.64.42.1/30 dev tailscale0
sudo ip link set tailscale0 up
sudo ip netns exec test-moshi-phone ip link set lo up
sudo ip netns exec test-moshi-phone ip addr add 100.64.42.2/30 dev test-phone0
sudo ip netns exec test-moshi-phone ip link set test-phone0 up
# The real machine uses 'tailscale ip -4'. This shim returns only the actual
# address of this disposable interface. No test asserts a real Tailnet handshake.
mkdir "$scratch/bin"
cat > "$scratch/bin/tailscale" <<'SH'
#!/bin/sh
test "$*" = "ip -4" && ip -o -4 addr show dev tailscale0 | awk '{split($4,a,"/");print a[1]}'
SH
chmod 0700 "$scratch/bin/tailscale"
export PATH="$scratch/bin:$PATH"
ssh-keygen -q -t ed25519 -N '' -f "$scratch/phone"
./install.py configure --server 100.64.42.1 --phone 100.64.42.2 --public-key "$scratch/phone.pub"
./install.py apply
./install.py check
workspace=$(docker ps -q --filter label=com.docker.compose.project=moshi-workspace --filter label=com.docker.compose.service=workspace)
key=$(docker exec "$workspace" cat /var/lib/moshi-hostkeys/ssh_host_ed25519_key.pub)
printf '[100.64.42.1]:2224 %s\n' "$key" > "$scratch/known"
phone=(sudo ip netns exec test-moshi-phone ssh -p 2224 -i "$scratch/phone" -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$scratch/known" -o ConnectTimeout=5 moshi@100.64.42.1)
# shellcheck disable=SC2016 # evaluated by the SSH session
"${phone[@]}" 'test "$(id -u)" = 10001 && test "$HTTPS_PROXY" = http://egress:3128 && tmux new-session -d -s ci && tmux has-session -t ci'
sudo ip netns exec test-moshi-phone ssh -tt -p 2224 -i "$scratch/phone" -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$scratch/known" moshi@100.64.42.1 'test -t 0'
ssh-keygen -q -t ed25519 -N '' -f "$scratch/unauthorized"
if sudo ip netns exec test-moshi-phone ssh -p 2224 -i "$scratch/unauthorized" -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$scratch/known" moshi@100.64.42.1 true; then exit 1; fi
"${phone[@]}" 'test ! -e /var/run/docker.sock && test ! -d /home/ultra && test ! -w /etc/ssh && test ! -w /var/lib/moshi-access/authorized_keys'
test "$(docker exec "$workspace" curl -sS --max-time 15 -o /dev/null -w '%{http_connect}' --proxy http://egress:3128 https://api.getmoshi.app/)" = 200
denied=$(docker exec "$workspace" curl -sS --max-time 5 -o /dev/null -w '%{http_connect}' --proxy http://egress:3128 https://example.org/ || :)
test "$denied" = 403
if docker exec "$workspace" curl --noproxy '*' -sS --max-time 3 https://1.1.1.1/ >/dev/null; then exit 1; fi
if docker exec "$workspace" getent hosts example.org; then exit 1; fi
if ssh -p 2224 -i "$scratch/phone" -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$scratch/known" -o ConnectTimeout=3 moshi@100.64.42.1 true; then exit 1; fi
# A lost apply marker must never make a real running stack immune to revocation.
cp "$XDG_CONFIG_HOME/moshi-workspace/trust.json" "$scratch/old-trust"
rm "$XDG_STATE_HOME/moshi-workspace/applied"
./install.py revoke
test -z "$(docker ps -q --filter label=com.docker.compose.project=moshi-workspace)"
if ./install.py check; then exit 1; else test "$?" = 3; fi

# A crash after quarantine but before writing the new trust configuration must
# never inherit or explicitly reauthorize the previous phone's public key.
cp "$scratch/old-trust" "$XDG_CONFIG_HOME/moshi-workspace/trust.json"
if ./install.py configure --server 100.64.42.1 --phone 100.64.42.2 --public-key "$scratch/phone.pub"; then exit 1; fi
./install.py configure --server 100.64.42.1 --phone 100.64.42.2
python3 - "$XDG_CONFIG_HOME/moshi-workspace/trust.json" "$scratch/old-trust" <<'PYTHON'
import json, sys
with open(sys.argv[1]) as current, open(sys.argv[2]) as old:
    new = json.load(current)
    assert not new["public_key"] and new["generation"] != json.load(old)["generation"]
PYTHON
