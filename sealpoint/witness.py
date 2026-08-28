"""Quorum anchoring across independent trust domains.

Why this module exists
----------------------
A supervisor review put the sharpest possible question to G3: the anchor
is three CVMs hosted by the very operator the threat model names as the
adversary, so reducing the rollback target from a gigabyte checkpoint to
a kilobyte ledger is *not obviously a security gain* -- a small ledger on
a counter-less TDX CVM is easier to roll back, not harder.

The objection is correct against a single anchor, and this module is the
answer rather than a rebuttal. Two observations drive it:

1. **A recovering worker has no memory.** After eviction it holds nothing
   but its measured image, so it cannot tell "this is the true head" from
   "this anchor was rolled back and this is now its head". Pinning the
   service identity proves *which* service answered, never that the
   service's state is current. One anchor therefore cannot self-certify.

2. **The size reduction is what makes escape affordable.** This is the
   argument the design was missing. A gigabyte checkpoint must stay in
   the operator's domain -- nobody mirrors terabytes of training state to
   a second provider per commit. A kilobyte ledger of *digests* carries
   no confidentiality, so it can be replicated to a different provider,
   a different trust domain, or a public transparency log for
   essentially nothing. The reduction gigabyte -> kilobyte converts an
   object that *must* live with the adversary into one that need not.

`QuorumAnchor` requires k of n independent anchors to agree on the
committed state, and refuses on divergence. Rolling back one anchor no
longer rolls back the guarantee: it produces a disagreement, and a
disagreement is a detection. To defeat it the adversary must roll back a
quorum *consistently* and prevent contradictory honest replies from entering
the comparison.

What this does and does not buy
-------------------------------
It does NOT make G3 unconditional. An adversary who controls a threshold
and makes the remaining members unavailable can win silently, and no arrangement of anchors
inside one trust domain escapes that. What it does is make the condition
*explicit and purchasable*: G3 holds while no operator or coalition can supply
k agreeing responders on its own, and the escape ladder is

    same-provider, multi-zone   (weakest; what the paper's testbed runs)
    second provider             (useful when threshold placement requires it)
    public transparency log     (strongest; digests are already public-safe)

Each rung costs more to operate and less to compromise. The paper states
which rung it evaluated rather than implying the strongest.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from .anchor import (AdmissionRecord, Anchor, CommitRecord, Receipt,
                     latest_commit, latest_epoch)


class AnchorDivergence(Exception):
    """Quorum members disagree about what has been committed.

    This is the rollback/equivocation signal. It is deliberately NOT a
    subclass of the recovery refusal type: divergence means the anchors
    themselves are inconsistent, which is a stronger and more alarming
    condition than a single stale object, and an operator should page on
    it rather than retry.
    """


class QuorumUnavailable(Exception):
    """Fewer than k members answered. An availability failure, not a
    security event -- kept distinct so it can never be counted as a
    detection in the RQ4 statistics."""


@dataclass(frozen=True)
class _Member:
    name: str
    anchor: Anchor
    domain: str          # trust domain label, e.g. "gcp-us-central1"


class QuorumAnchor(Anchor):
    """k-of-n anchoring. Append to all; require k to agree on the head.

    `members` is a list of (name, anchor, domain) triples. `domain` is
    not used for logic -- it is recorded so an evaluation can state
    honestly how many *independent* domains the quorum actually spans,
    which is the only thing that decides whether the adversary is inside
    it. Three anchors in one provider's three zones is a quorum of one
    domain, and this class will say so rather than let a reader assume
    otherwise.
    """

    def __init__(self, members: list[tuple[str, Anchor, str]],
                 threshold: int | None = None):
        if not members:
            raise ValueError("a quorum needs at least one member")
        self._m = [_Member(n, a, d) for n, a, d in members]
        self.threshold = threshold or (len(self._m) // 2 + 1)
        if self.threshold > len(self._m):
            raise ValueError("threshold exceeds member count")
        # Composite receipts, keyed by the synthetic index we hand out.
        self._composite: dict[int, list[tuple[str, Receipt]]] = {}
        self._seq = 0

    # -- honesty helper ----------------------------------------------------

    @property
    def independent_domains(self) -> int:
        """How many distinct trust domains the quorum actually spans.

        If this is 1, the quorum defends against an accident, not against
        the adversary of the paper's threat model. Evaluations must
        report it.
        """
        return len({m.domain for m in self._m})

    def describe(self) -> dict:
        by_domain: dict[str, int] = {}
        for member in self._m:
            by_domain[member.domain] = by_domain.get(member.domain, 0) + 1
        largest_domain = max(by_domain.values())
        if largest_domain >= self.threshold:
            caveat = (
                f"At least one trust domain controls {self.threshold} or more "
                "members, so that domain can supply an agreeing threshold if "
                "the remaining members are unreachable; comparator G3 does "
                "not survive that operator.")
        else:
            caveat = (
                f"No single trust domain controls the threshold of "
                f"{self.threshold}; the comparator fails closed against fewer "
                "than threshold controlled responders, but a coalition "
                "controlling a threshold can escape comparison if the rest "
                "are unreachable.")
        return {
            "members": [{"name": m.name, "domain": m.domain}
                        for m in self._m],
            "threshold": self.threshold,
            "independent_domains": self.independent_domains,
            "caveat": caveat,
        }

    # -- Anchor interface --------------------------------------------------

    def append(self, record: CommitRecord | AdmissionRecord) -> Receipt:
        """Append to every member; succeed if at least k accept."""
        got: list[tuple[str, Receipt]] = []
        errors: list[str] = []
        for m in self._m:
            try:
                r = m.anchor.append(record)
                if m.anchor.verify_receipt(r):
                    got.append((m.name, r))
                else:
                    errors.append(f"{m.name}: receipt failed verification")
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{m.name}: {type(exc).__name__}: {exc}")

        if len(got) < self.threshold:
            raise QuorumUnavailable(
                f"only {len(got)}/{len(self._m)} members accepted the "
                f"append, need {self.threshold}; {'; '.join(errors)}")

        self._seq += 1
        idx = self._seq
        self._composite[idx] = got
        digest = hashlib.sha256(
            json.dumps(sorted((n, r.head_hex) for n, r in got),
                       separators=(",", ":")).encode()).hexdigest()
        return Receipt(index=idx, head_hex=digest, mac_hex="quorum")

    def verify_receipt(self, receipt: Receipt) -> bool:
        parts = self._composite.get(receipt.index)
        if not parts or len(parts) < self.threshold:
            return False
        by_name = {m.name: m.anchor for m in self._m}
        ok = 0
        for name, r in parts:
            a = by_name.get(name)
            if a is not None and a.verify_receipt(r):
                ok += 1
        return ok >= self.threshold

    def proven_prefix(self, receipt: Receipt) -> list[dict]:
        """Return a prefix only if a quorum agrees on the HEAD it proves.

        This is where an anchor rollback is caught. Each member is asked
        for its own receipt-proven prefix; we compare what each reports.
        Agreement across k members yields that prefix. Disagreement raises
        AnchorDivergence naming the split -- the caller must refuse,
        because at least one member is lying or has been rolled back and
        no local information says which.

        **What the quorum agrees on, precisely.** Members are bucketed by
        the latest commit AND the highest epoch anywhere in the proven
        prefix, not by the prefix byte-for-byte. So agreement here proves
        the head plus that one derived term; it does not prove that the
        members hold identical histories. A record inserted below the head
        that carries no epoch is invisible to this check. That scope limit
        is deliberate and is recorded in `docs/decisions/FINDING-1.md`:
        the epoch is included because `recovery.recover` consumes it
        (`latest_epoch(prefix[:-1])` decides the epoch a recovery may
        open), and full prefix hashing was rejected because it would turn
        a member that legitimately missed an earlier append from a silent
        gap into a guaranteed refusal of every recovery.
        """
        parts = self._composite.get(receipt.index)
        if not parts:
            raise QuorumUnavailable("unknown quorum receipt")

        by_name = {m.name: m for m in self._m}
        views: list[tuple[str, str, dict | None, list[dict]]] = []
        for name, r in parts:
            m = by_name[name]
            try:
                pfx = m.anchor.proven_prefix(r)
            except Exception as exc:  # noqa: BLE001
                views.append((name, m.domain, None, []))
                continue
            views.append((name, m.domain, latest_commit(pfx), pfx))

        # Group members by the commit they believe is latest AND by the
        # highest epoch their prefix carries. The epoch term is what makes
        # an INSERTED record visible: a record injected below the head
        # leaves every member's latest commit identical, so bucketing on
        # the commit alone reported no divergence against a genuine fork
        # (observed live during P1, one member holding 14 records against
        # 13). It is the epoch, not the record count, that a downstream
        # recovery reads, so the epoch is what must agree.
        buckets: dict[str, list[tuple[str, str]]] = {}
        for name, domain, lc, pfx in views:
            key = ("none" if lc is None
                   else f"{lc['manifest_digest']}@{lc['step']}"
                        f"#{latest_epoch(pfx)}")
            buckets.setdefault(key, []).append((name, domain))

        best_key, best_members = max(buckets.items(),
                                     key=lambda kv: len(kv[1]))
        if len(best_members) < self.threshold:
            raise AnchorDivergence(
                f"no quorum on the latest commit: "
                f"{ {k: [n for n, _ in v] for k, v in buckets.items()} }")

        if len(buckets) > 1:
            # A quorum exists, but somebody disagrees with it. That
            # member has been rolled back, forked, or is lying. Refuse:
            # accepting the majority here would silently tolerate an
            # anchor compromise, which is exactly what G3 must not do.
            raise AnchorDivergence(
                f"anchor divergence detected: members report different "
                f"latest commits or prefix epochs (key is "
                f"manifest_digest@step#latest_epoch) "
                f"{ {k: [n for n, _ in v] for k, v in buckets.items()} }. "
                f"At least one anchor has been rolled back or forked.")

        for name, _domain, _lc, pfx in views:
            if name == best_members[0][0]:
                return pfx
        raise QuorumUnavailable("quorum member vanished between checks")
