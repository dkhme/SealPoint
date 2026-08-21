#!/usr/bin/env bash
# Drive the evacuation from the guest's real shutdown path, not from our clock.
#
# WHY THIS EXISTS. Section 8's RQ5 measures evacuation against a timer the
# benchmark sets: it decides when the window closes and stops. That is the right
# way to measure a rate, and it is the wrong way to establish that the mechanism
# is actually invoked by the platform, because nothing in the measured path is
# connected to any platform signal at all. Before this script there was no
# shutdown handler in the system: the evacuation was only ever called by a
# benchmark. The paper carries an [XX] for this and it should be earned or
# deleted, not quietly kept.
#
# WHAT IT INSTALLS. A systemd unit whose ExecStop runs the evacuation, ordered
# so that it runs while the network is still up and before shutdown.target. On
# an ACPI soft-off, which is what Google Cloud delivers both to a Spot
# preemption and to `gcloud compute instances stop`, systemd stops units and our
# ExecStop is what runs. Nothing in sealpoint/ is modified; the unit calls the
# existing benchmark entry point.
#
# WHAT IT CAN AND CANNOT ESTABLISH, stated up front so the result is not
# oversold. A manual stop is NOT a preemption. It delivers the same ACPI G2
# soft-off and therefore exercises the same guest path, but the metadata
# `instance/preempted` flag stays false and the grace period is Compute
# Engine's own, not the Spot notice. The runner records the flag and the
# achieved grace period rather than assuming either. So this establishes that
# the mechanism runs, unattended, on the platform's signal, and how much it gets
# out in the grace it is actually given. It does not establish the duration of a
# Spot notice, which the paper already says is the platform's to disclose.
#
# HEARTBEAT. The runner writes a timestamped line every 250 ms, fsynced, to a
# file on the boot disk. If the platform hard-kills the guest mid-evacuation
# there is no clean exit and no result JSON, and the last heartbeat is then the
# measurement: it dates the moment the power went, which is the only way to
# learn the grace period from inside. The boot disk survives because both
# instances were created with --instance-termination-action=STOP.
#
# Usage, on the instance:
#   bash 70_shutdown_evacuate.sh install     # install unit and runner
#   bash 70_shutdown_evacuate.sh dryrun      # ExecStop WITHOUT shutting down
#   bash 70_shutdown_evacuate.sh collect     # print what the last run recorded
#
# Then, from the workstation: gcloud compute instances stop sealpoint-w0
# and start it again; `collect` reads the record the stop left behind.
set -euo pipefail

RUNDIR=/var/lib/sealpoint-evac
RUNNER=/usr/local/bin/sealpoint-evacuate
UNIT=/etc/systemd/system/sealpoint-evacuate.service
USERHOME=${USERHOME:-/home/hungdang}
VENV=${VENV:-$USERHOME/venv/bin/python}
BUCKET=${SEALPOINT_BUCKET:-sealpoint-rq1-PROJECT_ID-uc1}
PROJECT=${SEALPOINT_PROJECT:-PROJECT_ID}

install_all() {
  sudo mkdir -p "$RUNDIR"
  sudo chmod 1777 "$RUNDIR"

  sudo tee "$RUNNER" > /dev/null <<RUNNER_EOF
#!/usr/bin/env bash
# Invoked by systemd on the way down. Everything it learns must reach the disk
# as it learns it, because it may be killed without warning.
set -uo pipefail
RUNDIR=$RUNDIR
STAMP=\$(date -u +%Y%m%dT%H%M%SZ)
OUT=\$RUNDIR/evac-\$STAMP
mkdir -p "\$OUT"

# Heartbeat first, so that even a failure to start the evacuation is dated.
(
  while true; do
    printf '%s %s\n' "\$(date -u +%Y-%m-%dT%H:%M:%S.%3NZ)" "\$(cat /proc/uptime | cut -d' ' -f1)" >> "\$OUT/heartbeat"
    sync -f "\$OUT/heartbeat" 2>/dev/null
    sleep 0.25
  done
) &
HB=\$!

# Was this a preemption or an operator stop? Record it, never assume it.
PREEMPTED=\$(curl -s -m 2 -H 'Metadata-Flavor: Google' \
  'http://metadata.google.internal/computeMetadata/v1/instance/preempted' \
  || echo UNREACHABLE)
MAINT=\$(curl -s -m 2 -H 'Metadata-Flavor: Google' \
  'http://metadata.google.internal/computeMetadata/v1/instance/maintenance-event' \
  || echo UNREACHABLE)
{
  echo "invoked_utc=\$(date -u +%Y-%m-%dT%H:%M:%S.%3NZ)"
  echo "metadata_preempted=\$PREEMPTED"
  echo "metadata_maintenance_event=\$MAINT"
  echo "signal_source=\$( [ "\$PREEMPTED" = TRUE ] && echo spot_preemption || echo acpi_soft_off_not_preemption )"
} > "\$OUT/context"
sync -f "\$OUT/context" 2>/dev/null

cd "$USERHOME"
# A 30 s window, and the choice matters, so here is the reasoning.
#
# This was 120 s, which could not have worked. Compute Engine's ACPI grace on a
# stop is about 90 seconds, so a 120 s window is truncated by construction: the
# process is hard-killed mid-window, no result JSON is ever written, and all the
# run yields is a heartbeat. That would have spent a stop/start cycle to learn
# nothing about the mechanism.
#
# 30 s fits inside the grace with roughly a minute to spare, so the window
# COMPLETES and writes its JSON. It also buys a cross-check that the longer
# window could not: RQ5's timer-driven 30 s row on the same 21 GiB state
# evacuates 6.50 GiB in four waves, so a shutdown-driven run of the same shape
# should land near it. Agreement means the trigger does not change the rate,
# which is exactly the claim the [XX] sentence needs. Disagreement would be a
# finding too.
#
# The heartbeat still runs, so a clean return is dated and the grace is bounded
# from below even in the good case.
#
# The anchor is left at its default, the local test double, deliberately. That
# is what the paper's RQ5 rows were measured against, and the point of this run
# is to vary the TRIGGER and nothing else; pointing it at live CCF would add a
# second difference and destroy the comparison. It follows that this run says
# nothing about anchoring under CCF, which is measured elsewhere.
# processes sealing and 16 upload streams are likewise the paper's RQ5
# configuration, not new choices.
#
# It runs 71_rq5_evacuate_only.py rather than `cloud_commit --rq5`, and that is
# forced rather than preferred. cloud_commit runs five other benchmark stages
# BEFORE it reaches the evacuation, about two minutes in total on this machine,
# so from the shutdown path the grace expires before the window it exists to
# measure has started. The first attempt recorded exactly that: exit 124, empty
# stdout. The driver calls the same rq5_window function with the same
# arguments and skips only the stages an evacuation does not need.
# The ledger and the local store go inside \$OUT, which this runner just
# created and owns. Pointing them at /tmp failed with EACCES under systemd even
# with User=root, and a shutdown path is not the place to debug sandboxing.
# Keeping the run's whole state in one directory is better hygiene anyway: the
# record and the ledger that produced it stay together.
timeout 75 $VENV -u $USERHOME/71_rq5_evacuate_only.py \
  --windows 30 --reps 1 \
  --upload-streams 16 --seal processes \
  --gcs-bucket $BUCKET --gcs-project $PROJECT --gcs-prefix rq5shutdown/ \
  --anchor-path "\$OUT/ledger" --local-store-dir "\$OUT/store" \
  --out "\$OUT/rq5_shutdown.json" > "\$OUT/stdout" 2>&1
echo "exit=\$?" >> "\$OUT/context"
echo "returned_utc=\$(date -u +%Y-%m-%dT%H:%M:%S.%3NZ)" >> "\$OUT/context"
kill \$HB 2>/dev/null
sync
RUNNER_EOF
  sudo chmod 755 "$RUNNER"

  # DefaultDependencies=no plus Before=shutdown.target puts the stop late in the
  # sequence; After=network-online.target means the network is torn down AFTER
  # us, which is what an upload during shutdown requires.
  #
  # Two edges here were wrong in opposite directions, and each cost a
  # stop/start cycle to find. Both are consequences of DefaultDependencies=no,
  # which removes the automatic dependencies a normal unit gets and makes the
  # author responsible for every one of them.
  #
  # Wants=, NOT Requires=. Requires= is a stop-propagation edge: when
  # network-online.target went down during shutdown, systemd stopped this unit
  # with it and killed the evacuation 6.8 s in, while the machine stayed up for
  # another 29 s. A grace period measured that way measures this unit file, not
  # the platform. The ordering we actually want comes from After=.
  #
  # Conflicts=shutdown.target is REQUIRED, and dropping Requires= exposed that.
  # DefaultDependencies=no also removes the implicit Conflicts=shutdown.target,
  # so with Requires= gone there was no edge left that stopped this unit at
  # poweroff at all: the second cycle powered off without ever running
  # ExecStop. Conflicts= is what causes the stop; Before= only orders it.
  sudo tee "$UNIT" > /dev/null <<UNIT_EOF
[Unit]
Description=SealPoint evacuation on the guest shutdown path
DefaultDependencies=no
After=network-online.target google-guest-agent.service
Wants=network-online.target
Before=shutdown.target reboot.target halt.target
Conflicts=shutdown.target reboot.target halt.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/true
ExecStop=$RUNNER
TimeoutStopSec=180
User=root

[Install]
WantedBy=multi-user.target
UNIT_EOF

  sudo systemctl daemon-reload
  sudo systemctl enable --now sealpoint-evacuate.service
  systemctl is-enabled sealpoint-evacuate.service
  systemctl is-active sealpoint-evacuate.service
  echo "installed. unit is armed; ExecStop fires on stop or on shutdown."
}

case "${1:-}" in
  install) install_all ;;
  dryrun)
    # Fires ExecStop without shutting the machine down, which is how to find
    # out whether the unit works before spending a stop/start cycle on it.
    echo "=== firing ExecStop via systemctl stop (machine stays up) ==="
    sudo systemctl stop sealpoint-evacuate.service
    sudo systemctl start sealpoint-evacuate.service
    ls -1t "$RUNDIR" | head -3
    ;;
  collect)
    latest=$(ls -1td "$RUNDIR"/evac-* 2>/dev/null | head -1)
    [ -z "$latest" ] && { echo "no evacuation record in $RUNDIR"; exit 1; }
    echo "=== $latest ==="
    cat "$latest/context" 2>/dev/null
    echo "--- heartbeat: first, last, count ---"
    head -1 "$latest/heartbeat" 2>/dev/null
    tail -1 "$latest/heartbeat" 2>/dev/null
    wc -l < "$latest/heartbeat" 2>/dev/null
    echo "--- result ---"
    [ -f "$latest/rq5_shutdown.json" ] && echo "rq5_shutdown.json present" \
      || echo "NO result json: the platform killed us before a clean return"
    tail -12 "$latest/stdout" 2>/dev/null
    ;;
  *) sed -n '1,45p' "$0"; exit 2 ;;
esac
