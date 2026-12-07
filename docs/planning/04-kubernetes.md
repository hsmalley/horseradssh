# Kubernetes (wish list)

Deferred by session answers 7-8: node SSH is enough for now, pod exec is desirable, `kubectl` is the discovery mechanism, and this whole document ranks behind [01](01-modernization.md)-[03](03-features-remediation-and-agents.md).

## Scope

Three separable features, in increasing order of effort:

| #   | Feature                         | What changes                                                                                                     | Priority |
| --- | ------------------------------- | ---------------------------------------------------------------------------------------------------------------- | -------- |
| K1  | Target discovery from `kubectl` | New inventory source: label selector or namespace resolves to a target list, fed into the existing cluster state | First    |
| K2  | Node access over SSH            | Nothing—nodes are SSH hosts (session answer 7)                                                                   | Free     |
| K3  | Exec into pods                  | New transport back end; no sshd, no host keys, ephemeral identity                                                | Later    |

## K1—discovery via kubectl

**Verified fact:** `radssh/extra_plugins/genders_plugin.py` already exists as an inventory source, so "resolve a name to a target set" has a precedent to follow.

Design points:

- Shell usage: something like `*k8s -l app=worker -n prod` populates or extends the current cluster, then normal fan-out applies.
- Discovery shells out to `kubectl` (session answer 8) rather than embedding the Kubernetes Python client—consistent with Mitogen's own `kubectl` method and avoids a heavy dependency for the common case.
- **Inference:** `kubectl get pods -o json` output is the natural target list; each target needs a stable display name (pod name plus namespace) and the container to exec into.
- Node targets remain plain hostnames; the same `*k8s` query can surface node IPs where the cluster exposes them.

## K3—pod exec transport

If the Mitogen back end ships (decided as [D11](00-vision-and-decisions.md) 2026-12-07; build in [docs/TODO.md](../TODO.md)), pod exec is largely pre-built: **Verified fact:** Mitogen exposes `Router.kubectl(pod, kubectl_path, kubectl_args)`, bootstrapping its Python interpreter inside the container through `kubectl exec`. That path requires Python in the container image.

If Paramiko remains the only back end, pod exec needs one of:

1. `kubectl exec -i` subprocess per pod, wrapped in the `Connection` interface (simple; process-per-host cost at N pods).
2. Kubernetes Python client streaming API (`stream.connect_get_namespaced_pod_exec`)—keeps everything in-process, adds the `kubernetes` dependency and kubeconfig/auth handling.

**Opinion:** start with option 1 if this ever ships. It matches the `kubectl`-as-tool decision (answer 8), needs no new dependency, and the transport interface from [02](02-transport-evaluation.md) hides it behind `connect()`.

Verification into pods has a third path worth knowing: **Verified fact:** testinfra ships a `kubectl` back end (`kubectl://pod?container=…&namespace=…`), so the D10 verification lane can audit pod state before any RadSSH pod-exec transport exists.

## Differences from SSH that the design must absorb

- **No host keys.** Pod identity comes from the API server's authentication; `known_hosts.py` policy doesn't apply. The transport interface must treat host-key verification as SSH-specific, not connection-generic.
- **Ephemeral targets.** Pods die and reschedule; a target list goes stale mid-session. Requires the cluster state to tolerate `unreachable` as normal, not error (the runbook semantics in [03](03-features-remediation-and-agents.md) already use `unreachable`).
- **Container users and shells.** Minimal images may lack a shell, and the exec user is fixed by the pod spec. Degraded-host survival (criterion 1 in [02](02-transport-evaluation.md)) applies here too: a container without Python still needs the ability to run dumb commands.
- **Fan-out limits.** `kubectl exec` subprocess-per-pod may hit process/fd limits at the same N where SSH does—reuses the Phase 2.4 baseline method from [01](01-modernization.md).

## Entry criteria

Work on this document starts when:

1. Phases 0-2 of [01-modernization.md](01-modernization.md) are done (package runs, tests exist).
2. The transport interface in [02-transport-evaluation.md](02-transport-evaluation.md) exists and has at least one back end behind it.
3. There is a use case in session scope: pod exec is needed for a real workload, not a hypothetical one.
