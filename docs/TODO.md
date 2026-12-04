# To-do list

Open work only. Closed items leave this file: the itemized record lives in [CHANGELOG.md](../CHANGELOG.md), the release highlights in [RELEASE_NOTES.md](../RELEASE_NOTES.md), the completion evidence for the modernization in [Planning → 01](planning/01-modernization.md), and the behavior itself in the test suite. The repository audits are retired—every finding closed; the reports remain in git history.

## Open

- [ ] **Extend the scale baseline to N=10,000 on loopback.** The harness side is done (2026-12-04: the fleet's fixed PIDs limit and the readiness loop's inherited `ControlMaster` mux leak each capped every run above 1000; both fixed in `benchmarks/sshd_fleet.sh`, and the fleet now authenticates 10000/10000 in ≈75 s). RSS may not be the wall after all—a clean N=5000 run measured 557 MB, extrapolating to ~1.1 GB at 10,000 (**Inference**, never measured). What blocks the row on this hardware is the control node: one thread per connection makes 10,000 hosts ~10,000 threads, which this machine can't carry, so the documented envelope is capped at N=1000 (re-confirmed clean 2026-12-04) with the single 5000 run as the high-water mark. The measured curve still sets the budget below; real-network 10,000 stays hard to test.
- [ ] **Add a session-wide output budget, behind that baseline.** The per-host `quota.bytes` default (4 MiB since 2026-12-04) bounds a session at N times the cap: 4 GiB at the assumed 1,000 hosts, 40 GiB at the 10,000 target. A fixed aggregate budget is the scale-free axis—set its number from the measured RSS curve when 10,000 becomes a real goal rather than an aspiration.

Feature sequencing lives in the [planning documents](planning/00-vision-and-decisions.md), each with its own Status line: modernization delivered, the transport spike hasn't run, runbooks wish-listed (step 3 demoted 2026-12-04: the shell is the product), the runbook schema proposed.
