# SealPoint — Google Cloud experiment runbook

> **SUPERVISOR PRESCREEN (2026-07-29): read `docs/experiment_plan_prescreen.md`
> before spending anything.** Only `cloud_commit` RQ1 and RQ5 are funded, on one
> Spot instance, and not until two free prerequisites land (a 25-vs-200 Gbps NIC
> fix and wiring the async path into `cloud_commit`). RQ4 is already done (skip
> it), RQ2 has no code (a student must build it), and the CPU-side benchmarks do
> not need the paid GPU. The "run every benchmark" reading below is superseded by
> that document.
>
> **BOTH PREREQUISITES ARE NOW CLEARED (2026-07-30). The run can proceed.**
> - *Async wiring:* DONE. `cloud_commit` now has a `stage_async_overlap`
>   that measures training throughput with and without concurrent commits,
>   so RQ1 reports contention rather than stall-over-interval. It runs
>   automatically; the new knobs are `--overlap-steps`,
>   `--overlap-commit-every`, `--overlap-matmul`.
> - *NIC figure:* nothing to fix. All nine prose mentions and both code
>   mentions already say 25 Gbps, and no bandwidth constant is hardcoded
>   anywhere — the benchmarks measure throughput. The only "200 Gbps" in
>   the tree is a logged open discrepancy in `docs/claim_evidence.md`,
>   which this run settles by measurement. Verify with
>   `grep -rn "Gbps" sections/ sealpoint/`.
>
> **What to provision is now in `docs/request_for_teacher.md`** — read it
> before creating anything. Short version: the credit expires and has no
> salvage value, so the plan uses the window rather than minimising spend.
> Request quota for 8 preemptible H100 across all three eligible regions,
> then create in this order: **A** (1 worker) + 3 anchors + bucket, which
> is what *this runbook* covers and what completes the paper's required
> experiments; then **B** (3 more workers, same zone) for the multi-worker
> re-admission claim that has no evidence yet; then **C** (2 workers, other
> zones) left running to harvest **real** Spot preemption events, which is
> the one RQ5 input that cannot be simulated.

---

## Smoke-test findings (supervisor, verified 2026-07-30)

A single confidential `a3-highgpu-1g` Spot instance was provisioned in
`us-central1-a` and the full `cloud_commit` pipeline ran end to end against a
real Cloud Storage bucket, at `--reps 1` with a tiny payload, purely to verify
the recipe before the funded run. It passed: `cuda=True`, the phase-one
GPU-to-CVM copy measured at about 2395 MiB/s, the real GCS upload path
exercised (sealed shards and manifests written to the bucket), RQ5 evacuation
anchored, and the TDX guest confirmed (`tdx: Guest detected` in the kernel log,
`cc_mode: CC status: ON`). The instance and bucket were then torn down.

Four setup facts the funded run must get right. Each one silently ruins the GPU
measurement if missed, and the first one is the most important.

1. **The confidential H100 boots CUDA-dead. This resolves the Step 3
   `# VERIFY`.** With `--confidential-compute-type=TDX` the GPU comes up in
   Confidential Compute "not-ready" state, and `torch.cuda.is_available()` is
   `False` with `CUDA error 802: system not yet initialized`, even though
   `nvidia-smi` already sees the card. Set the ready state once per boot, before
   any CUDA use:
   ```bash
   sudo nvidia-smi -pm 1                  # persistence mode on
   sudo nvidia-smi conf-compute -srs 1    # set GPU ready state = 1
   sudo nvidia-smi conf-compute -grs      # expect: "Ready state: ready"
   ```
   After `-srs 1`, `torch.cuda.is_available()` returns `True`. Without it, RQ1
   reports `cuda=False` and the phase-one term is never measured, which is the
   whole reason for provisioning the instance.

2. **The repo is private, so the Step 0 and Step 4 `git clone` fail on the
   instance** with "could not read Username for 'https://github.com'". Do not
   put a GitHub token on a shared instance. Ship the working tree from a machine
   that already has it: `gcloud compute scp` a tarball (exclude `.venv`), then
   extract on the instance.

3. **The accelerator image lacks `python3-venv`.** On
   `ubuntu-accelerator-2404-amd64-with-nvidia-580`, `python3 -m venv` fails with
   "ensurepip is not available". Run `sudo apt-get install -y python3.12-venv`
   before creating the venv.

4. **Install torch as plain `torch==2.13.0`, which resolves the Step 4
   `# VERIFY` on the CUDA index URL.** On the Linux instance the default PyPI
   wheel is already the CUDA build (`2.13.0+cu130`, verified working against
   driver 580); no `--index-url` is needed. The `+cpu` pin in `requirements.txt`
   is a local-dev artifact, so install torch separately and skip that pin. Also
   `pip install numpy`: the pins do not pull it in, and torch prints a benign
   "Failed to initialize NumPy" warning without it.

**Verified provisioning flags** (this exact `create` succeeded): machine
`a3-highgpu-1g`, `--image-family=ubuntu-accelerator-2404-amd64-with-nvidia-580
--image-project=ubuntu-os-accelerator-images`, `--provisioning-model=SPOT`,
`--maintenance-policy=TERMINATE`, `--confidential-compute-type=TDX`. The H100 is
built into the machine type, so no `--accelerator` flag is needed. The instance
service account needs `roles/storage.objectAdmin` on the bucket for the upload
path to work.

**One known-failing local test is expected at Step 1 and Step 4, and is not a
reason to halt.** `sealpoint/tests/test_gcs_store.py::test_retry_deadline_is_recorded`
fails whenever `google-cloud-storage` is installed, because it asserts a fake
client sends no retry policy while the real `google.api_core` Retry object is
attached. It fails on the instance too and does not touch the `cloud_commit`
run path. 139 of 140 tests pass. This is a test bug for a student to fix, not a
broken artifact.

---

**Audience: an AI coding agent (Claude Code) with `gcloud` access to a
Google Cloud project, being run by the project's supervisor. This
document assumes no prior context — everything you need is either in
this file or in a file it points you to.**

## What this is for

SealPoint is a research artifact (Python) implementing sealed,
rollback-fresh checkpointing for confidential ML training on Google
Cloud. The security core, test suite, and adversarial harness are
complete and already pass on ordinary hardware. What is missing is
**measurement on the real target platform** — a confidential
`a3-highgpu-1g` instance — because several of the paper's claims are
platform-specific and cannot be honestly measured anywhere else.

Your job: provision that platform, run the benchmarks the repo already
contains, commit the **raw results** back to GitHub, and stop. Do not
edit the paper's `.tex` files or interpret the results into prose — a
separate session handles integrating results into the manuscript. Your
output is data plus a short factual report, not analysis or narrative.

## Ground rules (read before running anything)

1. **The scarce resources are GPU quota and days-before-expiry, not
   money.** The credit has no salvage value, so do not optimise for
   spend. Request quota first — it is the only step with real latency
   (Step 2). Once the core run below is done, keep Spot instances alive
   with the preemption listener running for the rest of the window:
   every genuine eviction is an RQ5 data point that no simulated
   deadline can produce. Full plan and create-order:
   `docs/request_for_teacher.md`. Tear down when the window closes —
   billing does not care that the credit was meant to expire.
2. **There is no on-demand confidential A3.** `a3-highgpu-1g` is sold
   only as Spot or flex-start. If any command you're tempted to run
   implies on-demand, it's wrong — stop and re-read `docs/notes.md`.
3. **Never overwrite an existing file under `results_raw/` or
   `sections/`.** Every benchmark below is given an explicit `--out`
   pointing at a *new* filename so the commodity-laptop baselines
   already in the repo (referenced by the paper's prose) survive
   alongside your instance measurements. If a command in this runbook
   and the actual repo state disagree on a flag or default, trust
   `--help` on the actual script over this document, and note the
   discrepancy in your final report.
4. **Every `# VERIFY:` you meet is a real, unresolved uncertainty**,
   left by the session that wrote the code because it did not have a
   live instance to check against. Confirm it against Google's current
   documentation before relying on it, and record what you found in
   your final report so the next session doesn't have to re-derive it.
5. **You may create new files. Do not modify code, tests, or `.tex`
   files.** If a genuine bug blocks you, stop and report it precisely
   (file, line, symptom) rather than patching it yourself — someone
   with the paper's full context needs to make that call.

---

## Step 0 — Get the repo

```bash
git clone https://github.com/dkhme/CCPE_candidates.git
cd CCPE_candidates/SealPoint
git log --oneline -5   # sanity check you're on current main
```

Read, in order, before doing anything else:
- `docs/notes.md` — platform facts (exact machine type, zones,
  provisioning models) and every design/measurement finding so far.
  Treat this as ground truth; do not re-derive platform facts from your
  own memory.
- `docs/claim_evidence.md` — exactly which paper claims have evidence,
  which are `PENDING INSTANCE`, and which have none. Your job is to
  convert as many `PENDING INSTANCE` rows to `SUPPORTED` as the 3-day
  window allows.
- `README.md` — the claim-to-command index and what a "test double" is
  in this codebase (the local anchor and local store you'll be
  replacing with the real thing).
- `scripts/provision/README.md` — the provisioning scripts you'll run
  in Step 2, their cost, and their run order.

## Step 1 — Environment

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest sealpoint/tests/ -q -o "python_files=test_*.py *_test.py"
```
Expect all tests to pass (a couple skip if `google-cloud-storage` isn't
installed yet — install it, it's in `requirements.txt`, and re-run to
confirm those clear too). **If anything fails here, stop and report it
before provisioning anything** — a broken local suite means the cloud
run would just be measuring a broken artifact.

## Step 2 — GPU quota (do this first; it has approval latency)

```bash
export SEALPOINT_PROJECT=<your project id>
gcloud config set project "$SEALPOINT_PROJECT"
```

Check current quota, then request an increase if needed, **in all
three** eligible zones (confidential A3 exists nowhere else):
`europe-west4-c`, `us-central1-a`, `us-east5-a`. See
`scripts/provision/10_request_quota.sh` for the exact console
navigation and metric names it could confirm; anything it marks
`# VERIFY:` you should resolve directly against
https://cloud.google.com/compute/docs/gpus and the Quotas console
before filing. Request quota for **8 GPUs** (the full plan in
`docs/request_for_teacher.md` uses 6 — groups A, B, and C — and the
extra 2 are headroom for Spot reclaims), so later steps can run more
than one configuration in parallel.

Do not proceed to Step 3 until quota is confirmed in at least one zone.

## Step 3 — Provision

```bash
export SEALPOINT_BUCKET=<globally-unique-bucket-name>
export SEALPOINT_ZONE=us-central1-a   # or whichever zone got quota first
cd scripts/provision

# Dry run first -- prints what it would do, creates nothing:
SEALPOINT_DRY_RUN=1 bash 20_create_worker.sh flex-start
# Read the output. Then for real, twice (two workers), e.g.:
bash 20_create_worker.sh flex-start sealpoint-worker-1
bash 20_create_worker.sh flex-start sealpoint-worker-2
# If quota supports it and you want eviction/preemption data too,
# additionally create one or two spot workers the same way with `spot`
# in place of `flex-start`.

bash 30_create_anchor.sh     # three n2d SEV-SNP anchor VMs, one per zone
bash 40_create_bucket.sh     # Cloud Storage bucket, same region as the workers
```

`20_create_worker.sh` rejects any provisioning model other than
`spot`/`flex-start` on purpose — there is no correct way to make it
create an on-demand instance, because that instance would not be
confidential and would measure nothing relevant to this paper.

After each worker is created, it prints the manual post-install steps
(driver 580+, Linux Kernel Crypto API, GPU persistence mode, reboot).
Follow those, then confirm confidential-computing mode is actually
active (the script names the check it could not verify without a live
instance — resolve that `# VERIFY:` now, on the real hardware, and put
the confirmed command in your final report for the next person).

## Step 4 — SSH in and set up the runtime environment on each worker

```bash
gcloud compute ssh sealpoint-worker-1 --zone="$SEALPOINT_ZONE"
```
On the instance:
```bash
git clone https://github.com/dkhme/CCPE_candidates.git
cd CCPE_candidates/SealPoint
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
pip install torch --index-url https://download.pytorch.org/whl/cu124  # VERIFY: correct CUDA index URL for the driver actually installed; requirements.txt pins the +cpu build for local dev on purpose -- the instance needs the CUDA build, not that one.
python -m pytest sealpoint/tests/ -q -o "python_files=test_*.py *_test.py"
```
Same expectation as Step 1: everything should pass before you trust any
benchmark number that follows.

## Step 5 — Run the benchmarks (on the worker, over SSH)

Run each of these with `--reps 5` at minimum (the paper's stated
minimum seed count). Every command below writes to a **new** filename
so it never collides with the commodity-hardware baselines already
committed.

**RQ1 + RQ5 (the benchmark that needs the real instance and a real
bucket — this is the main reason you're here):**
```bash
python -m sealpoint.bench.cloud_commit \
  --reps 5 --shards 32 \
  --gcs-bucket "$SEALPOINT_BUCKET" --gcs-project "$SEALPOINT_PROJECT" \
  --out results_raw/cloud_commit_gcp.json

python -m sealpoint.bench.cloud_commit \
  --rq5 --rq5-windows 30,120 --rq5-reps 5 \
  --gcs-bucket "$SEALPOINT_BUCKET" --gcs-project "$SEALPOINT_PROJECT" \
  --out results_raw/cloud_commit_rq5_gcp.json
```

**Three things to check in the RQ1 output before you move on**, because
each is a number the paper's claims turn on and each can silently come
out meaningless:

1. `torch.cuda.is_available()` must be **True** in the provenance block.
   If it is False, `cloud_commit` skips the phase-one GPU→CVM snapshot
   entirely and hands back what a laptop already measured — the single
   most important reason for provisioning the instance at all.
2. The **`RQ1 STEADY-STATE OVERHEAD`** block must print a percentage and
   must NOT be accompanied by the `[CPU proxy: pessimistic]` marker. If
   many commits show as "skipped in-flight", the commit interval is
   shorter than a commit takes at that payload; raise
   `--overlap-commit-every` (or lower `--mb`) and re-run, and report
   both runs.
3. The **`MEASURED THREADING FAILURE`** caveat: on the laptop, threads
   gave 0.97× while the SHA-256 control scaled 4.5×, so sealing must use
   a process pool. Whether that verdict still holds on the instance's
   `cryptography` build and 26 vCPUs is a real open question — record
   whichever way it comes out.

**Re-run the CPU-side benchmarks on the instance's actual 26 vCPUs**
(the local versions were measured on a laptop; the sealing-parallelism
finding in `docs/notes.md` specifically depends on core count and
should be re-checked here):
```bash
python -m sealpoint.bench.commit_cost --mb 256 --shards 8 --reps 5 \
  --out results_raw/commit_cost_gcp.json

python -m sealpoint.bench.ablations --reps 5 \
  --out results_raw/ablations_gcp.json

python -m sealpoint.bench.manifest_scaling --reps 5 \
  --out results_raw/manifest_scaling_gcp.json

python scripts/probe_seal_parallelism.py > results_raw/probe_seal_parallelism_gcp.txt
```

**The adversarial harness (RQ4) — already fully supported on any
hardware, but re-run it here too so there's an on-instance confirmation
alongside the laptop result:**
```bash
python -m sealpoint.adversarial.harness
mv results_raw/adversarial_results.json results_raw/adversarial_results_gcp.json
```

If you have time and quota for it within the 3-day window, repeat the
above for a second model-size configuration or a Spot-provisioned
worker (for real eviction data), each to its own distinctly-named
output file.

## Step 6 — What is still genuinely unbuilt (do not try to force these)

Per `docs/claim_evidence.md`, RQ2 (recovery time decomposition
involving attestation and Cloud KMS key release) has **no benchmark at
all** in this repo yet — the attestation/Workload-Identity-Pool/KMS
integration doesn't exist as code. Do not attempt to fabricate a number
for it. Likewise, `sealpoint/ccf_anchor.py` is a client with no live CCF
service behind it; if you have time and this is explicitly asked of you
separately, standing up CCF/Nimble on the three anchor VMs is a
substantial task in its own right and should be scoped as its own piece
of work, not squeezed into this benchmarking pass.

## Step 7 — Report, commit, push, and tear down

Write **one new file**, `docs/gcp_run_report.md`, containing: which
zone/machine types/provisioning models you actually got, the exact
commands you ran, a plain-text summary table of the headline numbers
from each JSON (not interpretation — just what the numbers say), every
`# VERIFY:` you resolved and what you found, and anything that failed
or that you could not complete in the window.

```bash
git add results_raw/*_gcp.* docs/gcp_run_report.md
git status   # confirm nothing else is staged -- no .tex, no existing results_raw file
git commit -m "SealPoint: on-instance measurements from Google Cloud (a3-highgpu-1g)"
git push origin main
```

Then, **before you finish**, tear down everything you created:
```bash
cd scripts/provision
bash 90_teardown.sh
```
Confirm it actually deleted the instances (`gcloud compute instances
list`) before ending the session — a confidential H100 left running is
the most expensive possible way for this window to end.
