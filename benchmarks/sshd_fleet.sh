#!/bin/bash
# Launch the sshd fleet for the RadSSH scale baseline.
#
# One container, N sshd listeners on distinct ports, published on
# 127.0.0.1:BASE_PORT..BASE_PORT+N-1. Same loopback semantics as one
# container per host, without N-fold container overhead.
#
# Usage:
#   ./benchmarks/sshd_fleet.sh up    [count] [base_port]   # default 1000 22000
#   ./benchmarks/sshd_fleet.sh down
#
# WITH_PYTHON=1 adds python3 to the image (Mitogen's bootstrap needs a Python
# on the target). The default image keeps python3 out on purpose: a target
# with no Python is the degraded-host fixture, and it must stay pristine.
#
# FLEET_NAME runs a second fleet alongside the first (distinct ports too).
# EXTRA_MOUNTS adds podman run flags for the degraded fixtures, e.g. EXTRA_MOUNTS="-v /path/rotmp:/tmp:ro" or
# EXTRA_MOUNTS="--tmpfs /tmp:size=4096".
#
# TEST HARNESS ONLY. The container sshd runs StrictModes=no, the harness
# connects with StrictHostKeyChecking=no and PasswordAuthentication=no, and
# every key is a throwaway created on first "up" (private key 0600, never in
# git). All listeners bind 127.0.0.1 on a disposable rootless container.
# None of this configuration belongs anywhere outside a local benchmark.
set -euo pipefail

command -v podman >/dev/null 2>&1 || {
    echo "sshd_fleet.sh: podman not found on PATH - the fleet needs it" >&2
    exit 1
}

NAME="${FLEET_NAME:-horseradssh-fleet}"
WITH_PYTHON="${WITH_PYTHON:-0}"
if [ "$WITH_PYTHON" = "1" ]; then
    # Separate tag so the no-Python image stays cached and uncontaminated;
    # flipping the flag must never require rebuilding the other variant.
    IMAGE="localhost/horseradssh-sshd-fleet-py"
    PKGS="openssh-server openssh-client python3"
else
    IMAGE="localhost/horseradssh-sshd-fleet"
    PKGS="openssh-server openssh-client"
fi
KEY_DIR="${KEY_DIR:-/tmp/horseradssh-bench}"

action="${1:-up}"
count="${2:-1000}"
base_port="${3:-22000}"
last_port=$((base_port + count - 1))

case "$action" in
down)
    podman rm -f "$NAME" >/dev/null 2>&1 || true
    echo "fleet removed"
    exit 0
    ;;
up) ;;
*)
    echo "usage: $0 up|down [count] [base_port]" >&2
    exit 2
    ;;
esac

mkdir -p "$KEY_DIR"
if [ ! -f "$KEY_DIR/id_ed25519" ]; then
    ssh-keygen -t ed25519 -N '' -f "$KEY_DIR/id_ed25519" -q
fi

cat > "$KEY_DIR/entrypoint.sh" <<'ENTRY'
#!/bin/sh
set -u
BASE_PORT="${BASE_PORT:-22000}"
COUNT="${COUNT:-1000}"
mkdir -p /run/sshd /root/.ssh
cp /keys/id_ed25519.pub /root/.ssh/authorized_keys
chmod 700 /root/.ssh
chmod 600 /root/.ssh/authorized_keys
[ -f /etc/ssh/ssh_host_ed25519_key ] || ssh-keygen -t ed25519 -N '' -f /etc/ssh/ssh_host_ed25519_key -q
# sshd rejects group/other-readable host keys (this key landed 0640)
chmod 600 /etc/ssh/ssh_host_ed25519_key
failed=0
p=$BASE_PORT
end=$((BASE_PORT + COUNT - 1))
while [ "$p" -le "$end" ]; do
    /usr/sbin/sshd -p "$p" \
        -o "PidFile=/run/sshd-$p.pid" \
        -o "StrictModes=no" \
        -o "PasswordAuthentication=no" \
        -o "KbdInteractiveAuthentication=no" \
        -o "PubkeyAuthentication=yes" \
        -o "LogLevel=ERROR" || failed=$((failed + 1))
    p=$((p + 1))
done
echo "fleet ready: $COUNT listeners requested on $BASE_PORT-$end, spawn failures: $failed"
exec tail -f /dev/null
ENTRY
chmod +x "$KEY_DIR/entrypoint.sh"

# Unquoted on purpose: $PKGS and $KEY_DIR are this shell's, not the container's.
cat > "$KEY_DIR/Containerfile" <<CONTAINER
FROM docker.io/library/alpine:latest
RUN apk add --no-cache $PKGS
COPY entrypoint.sh /entrypoint.sh
ENTRYPOINT ["/entrypoint.sh"]
CONTAINER

# Always build: cached layers make this cheap, and entrypoint edits must land.
podman build -q -t "$IMAGE" -f "$KEY_DIR/Containerfile" "$KEY_DIR"

podman rm -f "$NAME" >/dev/null 2>&1 || true
# pids must scale with count: the N listener processes are live before any
# client connects, and each session grows with what it runs (measured on the
# 2000-listener fleet, 2026-12-07: a held Paramiko/OpenSSH session = 2 pids,
# a connected Mitogen session = 4 — two sshd-session, the resident target
# interpreter, and the boot command's shell — and a Mitogen session running
# a step that shells out to an external command reaches ~5, so a barrier
# step across the fleet needs ~6*count. The old 5*count+1024 pinned at 11024
# during a 2000-host remediation and shed 2179 CallErrors as target forks
# failed, while Paramiko stayed clean. pid_max on the host is 4194304, so
# the ceiling is a safety net, not a budget).
# Unquoted on purpose: EXTRA_MOUNTS is a flag list this shell must split
# (like $PKGS in the Containerfile above), not one container-side argument.
# shellcheck disable=SC2086
podman run -d --name "$NAME" \
    --pids-limit="$((count * 6 + 1024))" \
    --security-opt label=disable \
    -v "$KEY_DIR:/keys:ro" \
    -e BASE_PORT="$base_port" \
    -e COUNT="$count" \
    -p "127.0.0.1:$base_port-$last_port:$base_port-$last_port" \
    ${EXTRA_MOUNTS:-} \
    "$IMAGE" >/dev/null

echo "waiting for ssh handshakes on $base_port-$last_port ..."
# A bare TCP connect is not readiness: on a cold start the sshd listeners
# accept sockets ~2s before they can complete a handshake, and a fleet-wide
# benchmark fired into that window sees mass EOFError/reset failures that
# look like product bugs. Require a full handshake + pubkey auth everywhere.
pending="$KEY_DIR/pending-$count.txt"
seq "$base_port" "$last_port" > "$pending"
# Deadline scales with count: 10000 handshakes took ~75s at -P 64 on the
# 2026-12-04 host against a fixed 120s, which is too little margin to call
# reproducible. count/100 adds 100s at N=10000 and 1.2s at N=10.
deadline=$((SECONDS + 120 + count / 100))
while [ -s "$pending" ]; do
    if [ "$SECONDS" -ge "$deadline" ]; then
        echo "timed out with $(wc -l < "$pending") ports unauthenticated; last container logs:" >&2
        podman logs "$NAME" 2>&1 | tail -20 >&2
        exit 1
    fi
    # shellcheck disable=SC2016  # $1 is expanded by the inner sh, not this shell
    # ControlMaster/ControlPath=none: ~/.ssh/config may multiplex, and
    # ControlPersist yes turns every one of these N checks into a permanent
    # [mux] master holding its connection open — the fleet's sshd-session
    # processes then never exit, pids pile up to the limit, and every later
    # connect burst dies (verified 2026-12-04: 10000 masters, 30002 container
    # pids, a hard cap of 511 sessions at N=10000).
    xargs -a "$pending" -P 64 -I PORT sh -c \
        'ssh -p PORT -i "$1/id_ed25519" \
            -o IdentitiesOnly=yes -o StrictHostKeyChecking=no \
            -o UserKnownHostsFile=/dev/null -o BatchMode=yes \
            -o ControlMaster=no -o ControlPath=none \
            -o ConnectTimeout=3 -o LogLevel=ERROR \
            root@127.0.0.1 true >/dev/null 2>&1 || echo PORT' \
        _ "$KEY_DIR" > "$pending.next"
    mv "$pending.next" "$pending"
    [ -s "$pending" ] && sleep 0.5
done
echo "fleet up: $count listeners authenticated on 127.0.0.1:$base_port-$last_port"
