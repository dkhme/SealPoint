#!/usr/bin/env bash
# SealPoint testbed, step 20: create ONE confidential a3-highgpu-1g worker.
#
#   *** THIS IS THE FIRST SCRIPT THAT COSTS MONEY. ***
#
# Usage:
#     ./20_create_worker.sh <spot|flex-start> [instance-name]
#
# Examples:
#     ./20_create_worker.sh flex-start                 # controlled runs
#     ./20_create_worker.sh spot sealpoint-worker-1    # eviction studies
#
# Run it twice (once per name) to build the two-instance testbed: no
# multi-GPU confidential shape exists on this platform, so two instances is
# the smallest configuration that exercises sharding at all.
#
# Set SEALPOINT_DRY_RUN=1 to print the gcloud command and exit without
# creating anything. Do that first. Every flag below that carries a
# `# VERIFY:` comment is one you should confirm against the current Google
# Cloud documentation before you spend an hour of H100 time finding out.

set -euo pipefail
source "$(dirname "$0")/00_env.sh"

# --------------------------------------------------------------------------
# Provisioning model. NOT a default, NOT a free choice.
#
# There is NO on-demand confidential A3 on Google Cloud (docs/notes.md,
# verified 2026-07-28). Confidential a3-highgpu-1g capacity is sold as Spot
# or flex-start and nothing else. This is why the argument is required and
# why anything other than these two values is rejected loudly: a reviewer or
# a student WILL try `on-demand`, and a script that silently fell back to a
# default would either fail with an opaque API error or -- worse -- create a
# non-confidential instance and produce measurements that are not about this
# paper's system at all.
#
# The two models are also distinct EXPERIMENTAL vehicles and their numbers
# must never be substituted for one another (docs/notes.md, "Forbidden
# phrasings"): flex-start is non-preemptible once RUNNING, for up to a
# 7-day maximum run duration, and is what controlled steady-state runs use;
# Spot is preemptible on a 30 s default (120 s preview) notice and is what
# eviction studies use.
# --------------------------------------------------------------------------
if [[ $# -lt 1 ]]; then
  echo "ERROR: provisioning model is required." >&2
  echo "usage: $0 <spot|flex-start> [instance-name]" >&2
  exit 2
fi

MODEL="$1"
INSTANCE="${2:-${WORKER_NAMES[0]}}"

case "${MODEL}" in
  spot|flex-start)
    ;;
  *)
    # Everything else -- on-demand, standard, reservation, a typo -- lands
    # here and is refused with the reason, not with an API error.
    cat >&2 <<EOF
ERROR: provisioning model '${MODEL}' is not available for confidential A3.

Google Cloud offers confidential a3-highgpu-1g under EXACTLY TWO
provisioning models:

    spot         preemptible; 30 s best-effort shutdown notice by default,
                 120 s with the preview preemption-notice-duration setting.
                 Use for eviction studies (RQ5, natural evictions).

    flex-start   non-preemptible once RUNNING, maximum 7-day run duration.
                 Use for controlled steady-state runs (RQ1, RQ2, RQ3).

There is NO on-demand confidential A3. The on-demand model that serves
non-confidential A3 is not offered for the confidential variant, so
preemptibility is a condition of access, not a cost optimization -- this is
the platform fact the paper's abstract opens with. See docs/notes.md,
"Platform facts", verified against Google Cloud documentation 2026-07-28.

If you believe this has changed, re-verify against Google Cloud's own
documentation and update docs/notes.md FIRST; do not edit this script to
work around it.
EOF
    exit 2
    ;;
esac

sp_banner "Step 20: create confidential worker '${INSTANCE}' (${MODEL})"
echo "About to create ONE ${WORKER_MACHINE_TYPE} confidential instance in"
echo "${ZONE}, project ${PROJECT}, provisioning model '${MODEL}'."
echo "THIS COSTS MONEY FROM THE MOMENT IT REACHES RUNNING."
echo

# --------------------------------------------------------------------------
# Idempotency: if it already exists, do nothing rather than error out. Two
# instances with the same name is not a failure mode gcloud allows, but a
# script that dies here mid-sequence is annoying and encourages people to
# comment out safety checks.
# --------------------------------------------------------------------------
if gcloud compute instances describe "${INSTANCE}" \
      --project="${PROJECT}" --zone="${ZONE}" >/dev/null 2>&1; then
  echo "Instance '${INSTANCE}' already exists in ${ZONE}. Nothing to do."
  echo "Its current provisioning model:"
  gcloud compute instances describe "${INSTANCE}" \
      --project="${PROJECT}" --zone="${ZONE}" \
      --format="value(scheduling.provisioningModel,scheduling.onHostMaintenance)"
  echo
  echo "If you need the OTHER provisioning model, that is a DIFFERENT"
  echo "instance -- create it under a different name. Never relabel a"
  echo "flex-start measurement as a Spot one."
  exit 0
fi

# --------------------------------------------------------------------------
# Build the argument list.
# --------------------------------------------------------------------------
ARGS=(
  compute instances create "${INSTANCE}"
  --project="${PROJECT}"
  --zone="${ZONE}"
  --machine-type="${WORKER_MACHINE_TYPE}"

  # Intel TDX. This is what makes the instance a trust domain rather than an
  # ordinary A3, and without it every security claim in the paper is void.
  # VERIFY: the accepted value spelling for Intel TDX. `--confidential-compute-type`
  #         is documented with values SEV / SEV_SNP / TDX, but the older
  #         boolean `--confidential-compute` flag also still exists and is
  #         AMD-SEV-only. Confirm at
  #         https://cloud.google.com/confidential-computing/confidential-vm/docs/create-a-confidential-vm-instance
  #         and confirm with `gcloud compute instances create --help | grep -i confidential`.
  --confidential-compute-type=TDX

  # Required. Confidential VMs and GPU instances cannot live-migrate, so the
  # host-maintenance policy must be TERMINATE. docs/notes.md records this as
  # a platform fact: a reclaimed instance is a terminated instance, there is
  # no live migration, and that is precisely why the checkpoint lifecycle --
  # not the collective schedule -- decides whether the job survives.
  --maintenance-policy=TERMINATE

  # VERIFY: boot image. It must be a Confidential-VM-supported image WITH a
  #         GPU driver new enough for H100 confidential-compute mode (see
  #         the post-install notes below: driver 580+). The image family and
  #         project below are a PLACEHOLDER shape, not a verified pair --
  #         list what is actually available before running:
  #             gcloud compute images list --filter="name~'accelerator|confidential'" \
  #                 --standard-images --format="table(name,family,project)"
  #         and cross-check against Google's confidential-VM supported
  #         configurations page.
  # --image-family=<VERIFY>
  # --image-project=<VERIFY>

  # 21 GB of rank state per commit plus staging plus the model itself. 500 GB
  # is a starting point, not a measured requirement.
  --boot-disk-size=500GB
  --boot-disk-type=pd-balanced
)

case "${MODEL}" in
  spot)
    ARGS+=(
      --provisioning-model=SPOT
      # VERIFY: --instance-termination-action accepts STOP or DELETE. DELETE
      #         is chosen so an evicted instance does not silently accrue
      #         disk charges, but STOP is the right choice if you want to
      #         inspect the boot disk after a natural eviction -- which for
      #         RQ5 forensics you may well want. Decide deliberately.
      --instance-termination-action=DELETE
    )
    # The 120-second preemption notice duration is in PREVIEW
    # (docs/notes.md). RQ5 measures the completed evacuation fraction at
    # BOTH 30 s (default) and 120 s, so you need this lever for half of RQ5.
    # VERIFY: whether --preemption-notice-duration is an `instances create`
    #         flag, a project-level setting, or a preview feature requiring
    #         allowlisting, and what its accepted units are. Do not add it
    #         to the command blind; a rejected flag fails the whole create.
    #     gcloud compute instances create --help | grep -i preemption
    echo "NOTE: this instance uses the DEFAULT 30 s preemption notice."
    echo "      RQ5 also needs the 120 s preview duration -- see the"
    echo "      VERIFY comment in this script before configuring it."
    ;;
  flex-start)
    # VERIFY: the exact flex-start invocation. flex-start is delivered via
    #         Dynamic Workload Scheduler and its gcloud surface has moved
    #         between releases -- it may be `--provisioning-model=FLEX_START`
    #         on `instances create`, or it may require a resize-request /
    #         MIG-based flow rather than a direct instance create. Confirm
    #         against https://cloud.google.com/compute/docs/instances/create-flex-start-vm
    #         BEFORE running. A wrong flag here fails cheaply; a silently
    #         WRONG provisioning model produces a number the paper cannot use.
    ARGS+=(
      --provisioning-model=FLEX_START
      # Maximum run duration is 7 days for flex-start (docs/notes.md).
      # 24h is a deliberately conservative default: an experiment that
      # outlives your attention is how a credit budget disappears.
      # VERIFY: accepted duration format for --max-run-duration.
      --max-run-duration=24h
    )
    ;;
esac

sp_banner "The command"
printf 'gcloud'
printf ' %q' "${ARGS[@]}"
printf '\n\n'

if [[ "${SEALPOINT_DRY_RUN:-0}" == "1" ]]; then
  echo "SEALPOINT_DRY_RUN=1 -- not creating anything. Exiting."
  exit 0
fi

gcloud "${ARGS[@]}"

sp_banner "Created. Post-install steps are MANUAL -- read this."

cat <<'EOF'
The instance exists. It is NOT yet a usable confidential-GPU worker.
Google documents a required post-install sequence for H100
confidential-compute mode, and this script deliberately does NOT invent
command lines for it: the exact driver package, the exact kernel-crypto
enablement step, and the exact nvidia-smi invocation are things that must
be read off the current documentation, not guessed at, because getting
them wrong produces an instance that runs and reports plausible numbers
while NOT being in CC mode.

What the documented requirement is (docs/notes.md and the paper's Section 7):

  1. NVIDIA driver 580 or newer. Older drivers do not support H100
     confidential-compute mode on this platform.

  2. Enable the Linux Kernel Crypto API. GPU CC mode depends on it for the
     encrypted bounce-buffer path between the trust domain and the GPU.

  3. Enable GPU persistence mode.

  4. Reboot, then CONFIRM CC mode is actually on before running anything.

     The confirmation matters more than the steps. sealpoint/bench/cloud_commit.py
     reports GPU CC mode as "unknown" when it cannot detect it, and never
     as "off" -- so a run on a misconfigured instance will not lie to you,
     but it will also not stop you. Check it yourself:

         nvidia-smi conf-compute -f        # VERIFY the exact subcommand and
                                           # expected output for your driver
         python -c "import torch; print(torch.cuda.is_available())"

  Read the authoritative sequence at:
     https://cloud.google.com/confidential-computing/confidential-vm/docs/create-a-confidential-vm-instance
     https://docs.nvidia.com/confidential-computing/   (NVIDIA CC deployment guide)

Then, on the instance:

  5. Install the artifact's CUDA torch build, NOT the +cpu wheel pinned in
     requirements.txt for local development:

         pip install -r requirements.txt        # then REPLACE torch:
         pip install torch==2.13.0              # CUDA build
         python -c "import torch; print(torch.__version__, torch.cuda.is_available())"

     If torch.cuda.is_available() is False, STOP. cloud_commit.py will
     silently skip the phase-one GPU->CVM snapshot -- the one term that
     needs this instance -- and you will have paid for a run that measures
     what your laptop already measured.

  6. Sanity-check before benchmarking:

         python -m pytest sealpoint/tests/ -q -o "python_files=test_*.py *_test.py"
         python -m sealpoint.adversarial.harness

  7. Then the actual instance runs (see README.md's claim-to-command table):

         python -m sealpoint.bench.cloud_commit --reps 5 --shards 32 \
             --gcs-bucket "$SEALPOINT_BUCKET"
         python -m sealpoint.bench.cloud_commit --rq5 --rq5-windows 30,120 \
             --rq5-reps 5 --gcs-bucket "$SEALPOINT_BUCKET"

REMEMBER: 90_teardown.sh. A forgotten confidential H100 is the single
fastest way to lose a credit budget.
EOF
