#!/usr/bin/env python3
"""Cross-node NCCL all-reduce rate, with the environment as an explicit variable.

WHY THIS EXISTS. `results_raw/nccl_collective_rate_gcp.json` reports 9.08 MiB/s
at 64 MiB and 6.58 at 512 MiB between two confidential a3-highgpu-1g instances,
roughly 330 times below the 25 Gbps the interface advertises, and the paper
reports it as a platform finding whose cause it declines to guess at. That
measurement was taken with NCCL_IB_DISABLE=1, NCCL_P2P_DISABLE=1,
NCCL_NET_GDR_LEVEL=0 and NCCL_CUMEM_ENABLE=0, set by the probe itself on the
stated hypothesis that confidential mode cannot offer GPUDirect RDMA.

Those settings force NCCL onto a plain socket path with optimisations disabled,
so there are THREE candidate causes for the number, not one:

  a. confidential mode is slow for cross-node collectives;
  b. this zone, image, or instance pair is misconfigured;
  c. the probe's own environment crippled NCCL.

Only (a) is a finding. (b) and (c) are our own faults, and (c) is the cheapest to
test because it needs no new instances: run the same collective on the same
confidential pair with NCCL left alone. 9 MiB/s is pathological even for
single-stream TCP over a 25 Gbps link, which makes (c) a priori plausible.

Test (c) FIRST. Provision a non-confidential control pair only if the default
environment is also slow, because at that point (c) is eliminated and the
remaining question, (a) against (b), does need different hardware.

Usage, on both instances, rank 0 first:
    nccl_probe.py --rank 0 --master <rank0-ip> --env-mode default  --out probe.json
    nccl_probe.py --rank 1 --master <rank0-ip> --env-mode default

`--env-mode restricted` reproduces the original probe's environment exactly, so
the two modes are comparable on the same hardware in the same session. Any
environment variable already set in the shell is left alone and reported, so an
operator cannot silently be measuring a third configuration.

The watchdog is a hard timeout per collective, not a warning: the original probe
lost its 512 MiB measurement when a 45 s watchdog fired after the collective had
completed, so the default here is generous and the size list is ordered smallest
first to bank the cheap measurements before risking the expensive one.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time

# The original probe's environment, recorded in nccl_collective_rate_gcp.json
# under "nccl_env_set_by_probe". Reproduced verbatim so "restricted" means
# exactly what it meant then.
RESTRICTED = {
    "NCCL_SOCKET_IFNAME": "enp0s6",
    "NCCL_IB_DISABLE": "1",
    "NCCL_P2P_DISABLE": "1",
    "NCCL_NET_GDR_LEVEL": "0",
    "NCCL_CUMEM_ENABLE": "0",
}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rank", type=int, required=True, choices=(0, 1))
    ap.add_argument("--master", required=True, help="rank 0's internal IP")
    ap.add_argument("--port", type=int, default=29555)
    ap.add_argument("--env-mode", choices=("default", "restricted"),
                    default="default")
    ap.add_argument("--sizes-mib", default="1,64,512")
    ap.add_argument("--watchdog-s", type=float, default=300.0)
    ap.add_argument("--out", default=None, help="rank 0 only")
    args = ap.parse_args()

    # Apply the environment BEFORE torch imports, since NCCL reads it at init.
    preexisting = {k: v for k, v in os.environ.items() if k.startswith("NCCL_")}
    if args.env_mode == "restricted":
        for k, v in RESTRICTED.items():
            os.environ.setdefault(k, v)
    os.environ["MASTER_ADDR"] = args.master
    os.environ["MASTER_PORT"] = str(args.port)
    os.environ["RANK"] = str(args.rank)
    os.environ["WORLD_SIZE"] = "2"
    os.environ.setdefault("TORCH_NCCL_BLOCKING_WAIT", "1")
    os.environ["TORCH_NCCL_ASYNC_ERROR_HANDLING"] = "1"

    import torch                                    # noqa: PLC0415
    import torch.distributed as dist                # noqa: PLC0415

    if not torch.cuda.is_available():
        print("CUDA unavailable. On a confidential A3 this usually means "
              "`sudo nvidia-smi conf-compute -srs 1` has not been run since "
              "boot; a bare CUDA error 802 is the symptom.", file=sys.stderr)
        return 1
    torch.cuda.set_device(0)

    t0 = time.perf_counter()
    dist.init_process_group(
        backend="nccl", init_method="env://",
        timeout=__import__("datetime").timedelta(seconds=args.watchdog_s))
    init_s = time.perf_counter() - t0

    rows = []
    for mib in [int(x) for x in args.sizes_mib.split(",") if x.strip()]:
        n = mib * 1024 * 1024 // 4
        buf = torch.ones(n, dtype=torch.float32, device="cuda")
        # Warm the path once at this size, untimed, so the first measurement is
        # not paying for lazily created channels.
        dist.all_reduce(buf)
        torch.cuda.synchronize()
        dist.barrier()

        t = time.perf_counter()
        dist.all_reduce(buf)
        torch.cuda.synchronize()
        el = time.perf_counter() - t
        # Bus rate for a ring all-reduce moves 2(N-1)/N of the buffer per rank;
        # at N=2 that is exactly one buffer's worth each way. Report the plain
        # buffer-over-time figure, which is what the original probe reported, so
        # the two are comparable, and say so rather than dressing it up.
        rows.append({"size_mib": mib, "seconds": round(el, 4),
                     "mib_s_buffer_over_time": round(mib / el, 2)})
        if args.rank == 0:
            print(f"  {mib:5d} MiB  {el:8.3f} s  {mib / el:9.2f} MiB/s",
                  flush=True)
        del buf
        torch.cuda.empty_cache()

    if args.rank == 0 and args.out:
        out = {
            "_what": ("cross-node NCCL all-reduce, two ranks one GPU each, "
                      "with the NCCL environment as an explicit variable"),
            "_rate_definition": ("buffer bytes over wall time, matching the "
                                 "original probe in "
                                 "results_raw/nccl_collective_rate_gcp.json; "
                                 "NOT a ring-corrected bus bandwidth"),
            "env_mode": args.env_mode,
            "nccl_env_effective": {k: v for k, v in os.environ.items()
                                   if k.startswith("NCCL_")},
            "nccl_env_preexisting_in_shell": preexisting,
            "init_process_group_s": round(init_s, 3),
            "host": {
                "hostname": socket.gethostname(),
                "torch": torch.__version__,
                "nccl": ".".join(str(x) for x in torch.cuda.nccl.version()),
                "device": torch.cuda.get_device_name(0),
            },
            "all_reduce": rows,
        }
        with open(args.out, "w") as fh:
            json.dump(out, fh, indent=1, sort_keys=True)
        print(f"wrote {args.out}")

    dist.barrier()
    dist.destroy_process_group()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
