# Claims and their evidence

Every statement Tallyman makes in its README, board and reports, with how strongly it is backed.

- **REPRODUCIBLE**: anyone can re-run it from this repository without a model or a key.
- **RECORDED**: produced by a model-backed run; the run's artefacts are committed, and the deterministic part
  can be replayed.
- **MODELED**: an estimate or a judgement, not a measurement.
- **NOT CLAIMED**: listed so nobody reads it into the results.

| Claim | Tier | Evidence | Reproduce |
|---|---|---|---|
| An issue's fix is contained in a given published release | REPRODUCIBLE | `results/<n>/case.json` (merge SHAs, first release per PR) | `git merge-base --is-ancestor <sha> v<version>` on a clone of openminion |
| A verdict follows from the two runs | REPRODUCIBLE | `results/<n>/verdict.json`, rules in `src/tallyman/verdict.py`, `tests/test_verdict.py` | `tallyman replay <n>` |
| The probe ran against the official wheel, unmodified | REPRODUCIBLE | wheel SHA256 from PyPI and the RECORD check count in `verdict.json` | `tallyman replay <n>` provisions the wheel again |
| The probe was written by an OpenMinion agent from the acceptance note | RECORDED | `results/<n>/diagnostics.json`: attempts, run ids, session ids, per-purpose call counts, trial tables, approval decisions; `results/<n>/trials/` | `tallyman verify <n> --fresh` (needs a model key; a new run writes a new probe) |
| Model-backed checks exercise the SDK end to end | RECORDED | checks with scope `provider-scripted` talk to a local scripted endpoint | `tallyman replay <n>` |
| Backtest agreement with the maintainer's decisions | RECORDED | `results/eval/eval.json` and `results/eval/<n>/` | `tallyman eval …` (needs a model key) |
| Cost per issue | MODELED | token counts in `diagnostics.json` × the provider's list price at run time | — |
| OpenMinion findings (two new reports) | REPRODUCIBLE | `repro/storage_path_absolute.py`, `repro/power_user_scope.py` | run the scripts with `openminion==0.1.26` |
| OpenMinion findings already tracked upstream | RECORDED | issue numbers cited in `WHAT_WE_LEARNED.md`; our own run data in `diagnostics.json` | — |

## Not claimed

- That an `ACCEPTED` issue should be closed. The report is evidence for the maintainer, who decides.
- That a probe covers everything the acceptance note asks. Each check's claim is shown next to the note; items that
  need another environment are listed as `env-missing`.
- Live-provider behaviour. Model-backed checks use a scripted endpoint.
- Container-grade isolation of probes, or isolation from the network beyond the scrubbed environment.
- macOS results. The two platforms are Windows 11 and Linux under WSL.
