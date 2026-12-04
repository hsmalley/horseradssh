# To-do list

Open work only. Closed items leave this file: the itemized record lives in [CHANGELOG.md](../CHANGELOG.md), the release highlights in [RELEASE_NOTES.md](../RELEASE_NOTES.md), the completion evidence for the modernization in [Planning → 01](planning/01-modernization.md), and the behavior itself in the test suite. The repository audits are retired—every finding closed; the reports remain in git history.

## Open

- [ ] **Extend the scale baseline to N=10,000 on loopback.** `benchmarks/scale_baseline.py` records the ceiling, and the evidence stops at N=1000 loopback. Record RSS against N while extending it—connection state, not output buffers, is the suspected wall at 10,000, and the measured curve is what sets the budget below. Real-network 10,000 stays hard to test; the loopback run is the affordable half.
- [ ] **Add a session-wide output budget, behind that baseline.** The per-host `quota.bytes` default (4 MiB since 2026-12-04) bounds a session at N times the cap: 4 GiB at the assumed 1,000 hosts, 40 GiB at the 10,000 target. A fixed aggregate budget is the scale-free axis—set its number from the measured RSS curve when 10,000 becomes a real goal rather than an aspiration.

Feature sequencing lives in the [planning documents](planning/00-vision-and-decisions.md), each with its own Status line: modernization delivered, the transport spike hasn't run, runbooks wish-listed (step 3 demoted 2026-12-04: the shell is the product), the runbook schema proposed.
