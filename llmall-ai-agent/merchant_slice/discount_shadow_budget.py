"""Lab-only PostgreSQL reservation simulation; no runtime endpoint imports this module."""
from psycopg.pq import TransactionStatus
from marketing_projection import hashed

SCHEMA = (
    """CREATE TABLE wp10_shadow_pool (
        pool_id text PRIMARY KEY, ceiling integer NOT NULL CHECK (ceiling>=0))""",
    """CREATE TABLE wp10_shadow_current (
        shop text PRIMARY KEY, decision_hash text NOT NULL, owner_current boolean NOT NULL,
        dual_gate boolean NOT NULL, cap integer NOT NULL CHECK (cap>=0))""",
    """CREATE TABLE wp10_shadow_reservation (
        proposal text PRIMARY KEY, pool_id text NOT NULL REFERENCES wp10_shadow_pool,
        shop text NOT NULL, request_hash text NOT NULL, cents integer NOT NULL CHECK (cents>0))""",
)


def reserve(db, proposal, pool, shop, decision_hash, cents):
    if type(cents) is not int or cents<=0:
        raise ValueError("SHADOW_AMOUNT_INVALID")
    if db.info.transaction_status!=TransactionStatus.INTRANS:
        raise ValueError("SHADOW_TRANSACTION_REQUIRED")
    request=hashed([proposal,pool,shop,decision_hash,cents])
    # Portfolio serialization precedes reading the current guard, so request
    # state is rechecked after waiting. Guard writers lock/update the same row.
    ceiling=db.execute("SELECT ceiling FROM wp10_shadow_pool WHERE pool_id=%s FOR UPDATE",(pool,)).fetchone()
    if not ceiling:
        return "SHADOW_POOL_UNKNOWN"
    state=db.execute("""SELECT decision_hash,owner_current,dual_gate,cap
                        FROM wp10_shadow_current WHERE shop=%s FOR UPDATE""",(shop,)).fetchone()
    if not state or state[0]!=decision_hash or not state[1]:
        return "STALE_OR_REVOKED"
    if not state[2]:
        return "GUARD_OR_LEGACY_BLOCK"
    # Also serialize a duplicate proposal key across different pools.
    lock_key=int.from_bytes(bytes.fromhex(hashed(["proposal",proposal])[:16]),"big",signed=True)
    db.execute("SELECT pg_advisory_xact_lock(%s)",(lock_key,))
    prior=db.execute("SELECT request_hash FROM wp10_shadow_reservation WHERE proposal=%s",(proposal,)).fetchone()
    if prior:
        return "IDEMPOTENT_SHADOW_RESERVATION" if prior[0]==request else "SHADOW_IDEMPOTENCY_CONFLICT"
    used,store=db.execute("""SELECT COALESCE(sum(cents),0),
                           COALESCE(sum(cents) FILTER (WHERE shop=%s),0)
                           FROM wp10_shadow_reservation WHERE pool_id=%s""",(shop,pool)).fetchone()
    if used+cents>ceiling[0] or store+cents>state[3]:
        return "INSUFFICIENT_SHADOW_BUDGET"
    db.execute("INSERT INTO wp10_shadow_reservation VALUES (%s,%s,%s,%s,%s)",
               (proposal,pool,shop,request,cents))
    return "SHADOW_RESERVED"
