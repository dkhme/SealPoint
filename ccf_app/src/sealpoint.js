// SealPoint freshness anchor, server side.
//
// This is the CCF application half of the contract that
// sealpoint/ccf_anchor.py documents. The client polls GET /app/tx for the
// committed status, fetches GET /app/receipt, and verifies the receipt
// against a pinned service identity; this module only has to order records
// and hand back their ledger index.
//
// Two design notes that a reader will otherwise wonder about.
//
// 1. The index is assigned by this application, not taken from the CCF
//    sequence number. A CCF transaction cannot learn its own seqno while it
//    executes, because the seqno is assigned after execution: the JS API
//    offers getLastCommittedTxId, getStatusForTxId, and getViewForSeqno, and
//    none of them answers "what seqno am I". The application therefore keeps
//    a monotonic counter in the KV store and returns it in the response body.
//    The counter is what the client records as the receipt index, and it is
//    what the recovery path uses as the incarnation number. The CCF
//    transaction id still travels back in the x-ms-ccf-transaction-id header
//    and is what the client uses to fetch and verify the receipt.
//
// 2. The record content is bound into the receipt. post_record sets a claims
//    digest over the canonical record bytes, so the receipt's leaf covers
//    what was appended rather than merely proving that some transaction
//    happened at that index. A verifier holding the record can recompute the
//    digest and confirm the receipt is a receipt for that record. Without
//    this, a receipt proves ordering but not content.

const RECORDS = "public:sealpoint.records";
const META = "public:sealpoint.meta";

const KEY_NEXT_INDEX = "next_index";
const KEY_MAX_EPOCH = "max_epoch";

// latest_epoch in sealpoint/anchor.py returns -1 for an empty ledger, so the
// first admission opens epoch 0. This mirrors that convention exactly; a
// mismatch here would make the client and the service disagree about which
// epoch a recovery may open.
const EMPTY_LEDGER_EPOCH = -1;

function meta_get(key, fallback) {
  const raw = ccf.kv[META].get(ccf.strToBuf(key));
  if (raw === undefined) {
    return fallback;
  }
  return ccf.bufToJsonCompatible(raw);
}

function meta_set(key, value) {
  ccf.kv[META].set(ccf.strToBuf(key), ccf.jsonCompatibleToBuf(value));
}

function record_key(index) {
  return ccf.strToBuf(index.toString());
}

// Canonical bytes for the claims digest. Sorting the keys makes the digest
// reproducible on the client, which serialises with Python's json.dumps and
// therefore cannot be relied on to preserve insertion order.
function canonical_bytes(obj) {
  const keys = Object.keys(obj).sort();
  const ordered = {};
  for (const k of keys) {
    ordered[k] = obj[k];
  }
  return ccf.strToBuf(JSON.stringify(ordered));
}

function bad_request(message) {
  return {
    statusCode: 400,
    body: { error: message },
  };
}

export function post_record(request) {
  let record;
  try {
    record = request.body.json();
  } catch (e) {
    return bad_request("body is not valid JSON");
  }

  if (record === null || typeof record !== "object") {
    return bad_request("body must be a record object");
  }
  if (record.type !== "commit" && record.type !== "admission") {
    return bad_request(
      "record type must be 'commit' or 'admission', got " +
        JSON.stringify(record.type),
    );
  }
  if (typeof record.epoch !== "number" || !Number.isInteger(record.epoch)) {
    return bad_request("record must carry an integer epoch");
  }

  const maxEpoch = meta_get(KEY_MAX_EPOCH, EMPTY_LEDGER_EPOCH);

  // Transactional successor-epoch enforcement. sealpoint/recovery.py
  // documents a race branch where two concurrent recoveries both read the
  // same head and both try to open the same epoch. Enforcing the successor
  // here, inside the transaction that appends, removes that branch: CCF
  // serialises the two writes and the loser sees a stale maxEpoch and is
  // rejected. The client still re-verifies, so this is defence in depth
  // rather than the only check.
  if (record.type === "admission" && record.epoch !== maxEpoch + 1) {
    return bad_request(
      "admission epoch must be exactly max(epoch) + 1; ledger max is " +
        maxEpoch +
        " so the successor is " +
        (maxEpoch + 1) +
        " but the record asked for " +
        record.epoch,
    );
  }

  // A commit may not move the epoch backwards. An append-only ledger that
  // accepted a commit for a superseded epoch would let a stale worker write
  // into the history of a membership it no longer belongs to.
  if (record.type === "commit" && record.epoch < maxEpoch) {
    return bad_request(
      "commit epoch " +
        record.epoch +
        " is behind the ledger max " +
        maxEpoch,
    );
  }

  const index = meta_get(KEY_NEXT_INDEX, 0);

  ccf.kv[RECORDS].set(record_key(index), ccf.jsonCompatibleToBuf(record));
  meta_set(KEY_NEXT_INDEX, index + 1);
  if (record.epoch > maxEpoch) {
    meta_set(KEY_MAX_EPOCH, record.epoch);
  }

  ccf.rpc.setClaimsDigest(
    ccf.crypto.digest("SHA-256", canonical_bytes(record)),
  );

  return { body: { index: index } };
}

function parse_query(request) {
  const out = {};
  if (!request.query) {
    return out;
  }
  for (const kv of request.query.split("&")) {
    const eq = kv.indexOf("=");
    if (eq === -1) {
      out[decodeURIComponent(kv)] = undefined;
    } else {
      out[decodeURIComponent(kv.slice(0, eq))] = decodeURIComponent(
        kv.slice(eq + 1),
      );
    }
  }
  return out;
}

function parse_index(raw, fallback) {
  if (raw === undefined || raw === "") {
    return fallback;
  }
  const n = Number(raw);
  if (!Number.isInteger(n) || n < 0) {
    return null;
  }
  return n;
}

export function get_records(request) {
  const q = parse_query(request);
  const nextIndex = meta_get(KEY_NEXT_INDEX, 0);

  const from = parse_index(q.from, 0);
  const to = parse_index(q.to, nextIndex === 0 ? 0 : nextIndex - 1);
  if (from === null || to === null) {
    return bad_request("'from' and 'to' must be non-negative integers");
  }

  // Explicit ascending iteration by index. Algorithm 2 in the paper depends
  // on the prefix being in ledger order, and the client asserts it, so the
  // order is produced here rather than left to map iteration order.
  const out = [];
  const last = Math.min(to, nextIndex - 1);
  for (let i = from; i <= last; i++) {
    const raw = ccf.kv[RECORDS].get(record_key(i));
    if (raw === undefined) {
      continue;
    }
    out.push({ index: i, record: ccf.bufToJsonCompatible(raw) });
  }
  return { body: out };
}

export function get_head(request) {
  const nextIndex = meta_get(KEY_NEXT_INDEX, 0);
  return {
    body: {
      next_index: nextIndex,
      max_epoch: meta_get(KEY_MAX_EPOCH, EMPTY_LEDGER_EPOCH),
      count: nextIndex,
    },
  };
}
