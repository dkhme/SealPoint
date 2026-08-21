# SealPoint testbed provisioning

Bash scripts that stand up the Google Cloud testbed the paper's Section 8
describes: two confidential `a3-highgpu-1g` workers (Intel TDX + H100 in CC
mode), a three-node `n2d` SEV-SNP freshness anchor, and a Cloud Storage
bucket in the fleet's region.

Written for Bash — run them from Cloud Shell, from the instance, or from Git
Bash on Windows.

## > COSTS START AT STEP 20 <

Steps 00 and 10 create nothing and cost nothing. **`20_create_worker.sh` is
the first script that spends money**, and it spends it on a confidential
H100. `30_create_anchor.sh` adds three small CVMs (on the order of
USD 0.5/hour combined). `40_create_bucket.sh` is noise.

Read `20_create_worker.sh` before running it, and run it once with
`SEALPOINT_DRY_RUN=1` first.

**Run `90_teardown.sh` when you are done.** flex-start instances run for up
to seven days without preemption; that is the feature, and it is also how a
credit budget disappears while you are not looking.

## Run order

| Step | Script | Cost | What it does |
|---|---|---|---|
| 0 | `00_env.sh` | — | **Sourced by the others**, not run directly. Defines and validates project, zone, region, machine types, instance names, bucket. Rejects a zone that is not one of the three confidential-A3 zones. |
| 1 | `10_request_quota.sh` | none | **Do this first — it has approval latency (days).** Prints your current GPU quota and the console URLs plus the exact per-zone requests to file. Quota requests are console-driven; the manual steps are marked `MANUAL`. |
| 2 | `20_create_worker.sh <spot\|flex-start> [name]` | **$$$** | Creates ONE confidential `a3-highgpu-1g`. Run twice (different names) for the two-instance testbed. Rejects any provisioning model other than `spot` or `flex-start`. Prints the required manual driver / CC-mode post-install steps. |
| 3 | `30_create_anchor.sh` | $ | Creates the three `n2d` SEV-SNP anchor nodes, one per zone. Both former `# VERIFY` markers are resolved. |
| 3b | `30b_build_ccf_image.sh` | none | Builds the CCF 7.0.10 container image on an anchor VM from the Azure Linux RPM, base pinned by the digest CCF's own `reproduce.json` names. |
| 3c | `31_ccf_node.sh`, `32_ccf_governance.sh`, `33_ccf_trust_nodes.sh`, `34_ccf_join_seeded.sh` | none | Start or join a node, activate the member and deploy the app bundle, trust joiners, and handle the snapshot-seeded join. |
| 3d | `35_ccf_measure.py`, `36_ccf_quorum_validate.py`, `37_ccf_rollback_validate.py`, `38_ccf_capture_fixture.py` | none | Measure append and receipt latency, validate the quorum, validate single-member rollback refusal, and capture the offline receipt fixture. |
| 4 | `40_create_bucket.sh` | ¢ | Creates the bucket in the fleet's region (a cross-region bucket would make RQ1's upload term measure the WAN instead). |
| 5 | `50_p6_kms.sh` | ¢ | Cloud KMS custody of `K_J`: keyring, symmetric key, wrapped key, two service accounts, decrypter-only bindings, and the `DATA_READ` audit config that makes a release observable. Read its header before running: it changes a project-level IAM policy. |
| 5b | `51_create_p6_workers.sh` | ¢ | Two `c3-standard-4` TDX VMs, one per principal, for the key-release validation. |
| 5c | `52_p6_release.py` | none | Runs on an instance. Releases `K_J`, reads the TDX measurement, and writes one JSON record. `--expect {released,refused}` makes a negative control self-checking. |
| 5d | `53_p6_teardown.sh` | none | Undoes step 5. A KMS keyring and key cannot be deleted on Google Cloud, so it destroys the key version and says what is left. |
| 6 | `run1.sh`, `run1b.sh` | — | Single-node bench launchers, run ON the worker. `run1.sh` is the size-curve launcher (nccl, `--batch 4`) and every constant in it is read back out of `fsdp_overhead_124m_5k_rep1_gcp.json`. **`run1b.sh` is only for the `dcp_asyncsave` rung**, which forces a CPU-inclusive process group; its figures must not be quoted alongside the curve without saying so. |
| 6b | `chain8_asyncsave_124m.sh`, `chain9_89m_curve.sh` | — | The 2026-08-08 chains. Chain 8 is the named-artifact ladder rung at N=3. Chain 9 is the 1.00 GiB curve point, and it gates on a 40-step smoke run before paying for three full ones. |
| 7 | `67_s1a_readmission_run.sh` | — | Five re-admission episodes against the live anchor, as root for the TDX half. Passes `SEALPOINT_SRC` explicitly: under `sudo`, `expanduser("~")` becomes `/root`, the `sealpoint` import fails, both attestation stages report unavailable, and the run still exits zero. |
| 7b | `68_s1b_two_domain_kms.sh` | — | The two-trust-domain commit with distinct KMS principals, five episodes. Run on **both** instances, rank 0 first. Three traps are handled in it and commented: one wrapped ciphertext per job id (the AAD binds to the job id), `--epoch 0` so the ranks agree the epoch inside the program rather than each reading it, and a per-episode master port because reusing one makes the rendezvous flaky in a way that surfaces as an authenticated-decryption failure. |
| 7c | `69_wrap_job_key_in_vm.py` | ¢ | Generates `K_J` and wraps it once per job id **inside** the confidential VM, so the plaintext never leaves the trust domain. Needs `cloudkms.cryptoKeyEncrypter` on the KEK, which is not granted by default and should be revoked at teardown. |
| 8 | `72_reshard_two_phase.sh` | — | Writes a commit at world size 1 and loads it at world size 2, so DCP re-shards for real. CPU collectives, and the header says why. Against the deployed anchor it cannot complete: recovery is entered per rank and appends one admission each. |
| 9 | `90_teardown.sh [--yes]` | none | Deletes everything steps 2 to 4 created, with confirmation. The bucket is a **second, separate** confirmation because it holds the raw evidence. **Remove IAM bindings BEFORE deleting a service account**, or a `deleted:serviceAccount:...?uid=` tombstone is left on the resource; this campaign inherited one such tombstone on `job-kek` from step 5 and cleared it on 2026-08-08. |

## Configuration

Nothing is hardcoded. Everything comes from the environment, and a missing
required variable is a hard error with an explanation — a wrong project ID
baked into a script is how you create a paid H100 somewhere you did not
intend.

```bash
export SEALPOINT_PROJECT=my-project-1234      # required
export SEALPOINT_BUCKET=my-sealpoint-ckpt     # required, globally unique
export SEALPOINT_ZONE=us-central1-a           # optional, default us-central1-a
export SEALPOINT_PREFIX=sealpoint             # optional, resource-name prefix
export SEALPOINT_ANCHOR_ZONES=...             # optional, comma-separated, 3 zones
export SEALPOINT_DRY_RUN=1                    # print commands, create nothing
```

**Zones.** Confidential `a3-highgpu-1g` exists in exactly three zones —
`europe-west4-c`, `us-central1-a`, `us-east5-a` — and nowhere else
(`docs/notes.md`, verified against Google Cloud documentation 2026-07-28).
`00_env.sh` rejects anything else rather than letting you discover it as an
opaque quota error. Request quota in **all three**: capacity, not budget, is
the binding constraint here, and an approval in a zone with no free capacity
this week is worth nothing.

**Provisioning models.** There is no on-demand confidential A3. `spot`
(preemptible, 30 s default / 120 s preview notice) and `flex-start`
(non-preemptible once RUNNING, 7-day maximum) are the only two, and they are
distinct experimental vehicles: a flex-start measurement reported as a Spot
result is a claim about a workload that never ran. `20_create_worker.sh`
refuses any other value with the reason spelled out.

## `# VERIFY:` markers

Several `gcloud` flags in these scripts carry a `# VERIFY:` comment naming
exactly what to confirm and where. That is deliberate and follows the
convention already used in this codebase (`sections/10_discussion_conclusion.tex`,
`sealpoint/ccf_anchor.py`, `TEE_Aligned_Confidential_FSDP_wip.md`).

Google Cloud is a fast-moving product surface, and these scripts run against
paid confidential hardware. **A wrong flag that looks confident is worse
than a flagged uncertainty**: it either fails with an opaque error after you
have started paying, or — much worse — succeeds and produces measurements of
something other than the system the paper describes. Where the exact syntax
could not be verified from primary documentation, the script says so and
points at the documentation instead of guessing.

Confirm every `# VERIFY:` before your first real run. The main ones:

- the Intel TDX / SEV-SNP `--confidential-compute-type` value spellings,
- the boot image family and project (must support confidential VMs **and**
  carry a GPU driver new enough for H100 CC mode),
- the exact flex-start invocation (its gcloud surface has moved between
  releases and may involve a resize-request flow rather than a direct
  `instances create`),
- whether `--preemption-notice-duration` (the 120 s preview lever RQ5 needs)
  is an `instances create` flag, a project setting, or allowlisted,
- the GPU quota metric names for confidential/flex-start capacity.

## What these scripts do NOT do

- **No attested key release.** Steps 5 to 5d build the Cloud KMS custody of
  `K_J` and measure it, but the principal is an ordinary service account
  authorized by IAM. The Google Cloud Attestation to Workload Identity Pool
  to Cloud KMS path in the paper's Section 7 is NOT configured, because a bare
  TDX VM cannot obtain a token such a pool accepts. See
  `sealpoint/keyrelease.py` for the three independent reasons and
  `docs/gcp_p1_p6_report.md` for what that costs the claims. A genuine TDX
  hardware measurement IS recorded, but it is not verified against Intel
  collateral, so it is never described as attested.
- **No driver installation.** `20_create_worker.sh` prints the documented
  requirement (NVIDIA driver 580+, enable the Linux Kernel Crypto API,
  enable persistence mode, reboot, then *confirm* CC mode is on) and points
  at Google's and NVIDIA's documentation rather than inventing command
  lines that must be exactly right.

## Before you benchmark on a paid instance

The whole point of this directory is that you arrive at the instance with
nothing left to debug. Everything below runs today on any machine:

```bash
python -m pytest sealpoint/tests/ -q -o "python_files=test_*.py *_test.py"
python -m sealpoint.adversarial.harness
python -m sealpoint.bench.commit_cost --mb 64 --shards 8 --reps 5
python -m sealpoint.bench.cloud_commit --reps 5     # local-store dry run
```

On the instance, before the first paid benchmark:

```bash
python -c "import torch; print(torch.__version__, torch.cuda.is_available())"
```

If that prints `False`, stop. `cloud_commit.py` will skip the phase-one
GPU→CVM snapshot — the one term that needs this instance — name the skip in
its caveats, and hand you a run that measures what your laptop already
measured.

See `../../README.md` for the full claim-to-command table.
