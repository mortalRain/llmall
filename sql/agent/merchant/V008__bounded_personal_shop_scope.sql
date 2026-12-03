-- Preserve the deferred shop constraint and the legacy three-shop contract.
CREATE OR REPLACE FUNCTION ops.check_three_shops() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, ops, pg_temp AS $$
DECLARE
    target uuid := NEW.task_id;
    shop_count int;
    is_personal boolean;
BEGIN
    SELECT task_owner_user_id IS NOT NULL INTO STRICT is_personal FROM ops.ops_task WHERE task_id = target;
    SELECT count(*) INTO shop_count FROM ops.ops_task_shop WHERE task_id = target;
    IF is_personal THEN
        IF shop_count NOT BETWEEN 1 AND 3 THEN
            RAISE EXCEPTION 'MERCHANT_SHOP_COUNT_INVALID' USING ERRCODE = '23514';
        END IF;
    ELSIF shop_count <> 3 THEN
        RAISE EXCEPTION 'THREE_SHOPS_REQUIRED' USING ERRCODE = '23514';
    END IF;
    RETURN NULL;
END;
$$;

CREATE OR REPLACE FUNCTION ops.admit_task(
    p_task uuid, p_run uuid, p_workspace uuid, p_owner uuid, p_actor uuid, p_idem uuid,
    p_request_hash ops.sha256, p_request_bytes bytea, p_authorization_hash ops.sha256,
    p_input_hash ops.sha256, p_input jsonb, p_shops numeric[], p_deadline timestamptz
) RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, ops, pg_temp AS $$
DECLARE
    existing ops.ops_task%ROWTYPE;
    received_at timestamptz;
BEGIN
    -- Spring checks live authorization and scope before calling this function.
    PERFORM gate_id FROM ops.ops_admission_gate WHERE gate_id = 1 AND mode <> 'RESTORE_QUARANTINED' FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'ADMISSION_QUARANTINED' USING ERRCODE = '55000';
    END IF;
    SELECT * INTO existing FROM ops.ops_task
     WHERE workspace_id = p_workspace AND owner_id = p_owner
       AND kind = 'PORTFOLIO_ANALYSIS' AND idem_key = p_idem;
    IF FOUND THEN
        IF existing.request_hash IS DISTINCT FROM p_request_hash
            OR existing.request_bytes IS DISTINCT FROM p_request_bytes THEN
            RAISE EXCEPTION 'IDEMPOTENCY_CONFLICT' USING ERRCODE = '23505';
        END IF;
        RETURN existing.task_id;
    END IF;

    received_at := clock_timestamp();
    -- The deferred constraint still requires three shops unless admit_personal_task
    -- binds the stored row to the authenticated business user in this transaction.
    IF p_shops IS NULL OR cardinality(p_shops) NOT BETWEEN
        (CASE WHEN p_workspace = '00000000-0000-0000-0000-000000000038' THEN 1 ELSE 3 END) AND 3
        OR EXISTS (
        SELECT FROM unnest(p_shops) AS shop(id) WHERE id IS NULL OR id <> trunc(id)
    ) THEN
        IF p_workspace = '00000000-0000-0000-0000-000000000038' THEN
            RAISE EXCEPTION 'MERCHANT_SHOP_COUNT_INVALID' USING ERRCODE = '23514';
        END IF;
        RAISE EXCEPTION 'THREE_SHOPS_REQUIRED' USING ERRCODE = '23514';
    END IF;
    IF substring(p_idem::text, 15, 1) IS DISTINCT FROM '7'
        OR substring(p_idem::text, 20, 1) NOT IN ('8','9','a','b') THEN
        RAISE EXCEPTION 'UUIDV7_REQUIRED' USING ERRCODE = '23514';
    END IF;
    IF to_timestamp((('x' || left(replace(p_idem::text, '-', ''), 12))::bit(48)::bigint) / 1000.0)
        NOT BETWEEN received_at - interval '24 hours' AND received_at + interval '60 seconds' THEN
        RAISE EXCEPTION 'IDEMPOTENCY_KEY_EXPIRED' USING ERRCODE = '23514';
    END IF;

    INSERT INTO ops.ops_task (
        task_id, run_id, workspace_id, owner_id, created_by, kind, idem_key, request_hash,
        request_bytes, authorization_snapshot_hash, input_binding_hash, input_binding,
        state, version, created_at, queued_at, status_updated_at, updated_at, deadline_at
    ) VALUES (
        p_task, p_run, p_workspace, p_owner, p_actor, 'PORTFOLIO_ANALYSIS', p_idem, p_request_hash,
        p_request_bytes, p_authorization_hash, p_input_hash, p_input, 'QUEUED', 2,
        received_at, received_at, received_at, received_at, p_deadline
    );
    INSERT INTO ops.ops_task_shop (task_id, shop_id, ordinal)
    SELECT p_task, shop_id, ordinal FROM unnest(p_shops) WITH ORDINALITY AS shops(shop_id, ordinal);
    PERFORM ops.append_event(p_task, NULL, 'ACCEPTED', 'USER', p_actor, 'ACCEPTED', NULL, NULL, NULL);
    PERFORM ops.append_event(p_task, 'ACCEPTED', 'QUEUED', 'SPRING', NULL, 'QUEUED', NULL, NULL, NULL);
    RETURN p_task;
END;
$$;

CREATE OR REPLACE FUNCTION ops.read_tenant_tasks(
    p_scope uuid, p_task uuid, p_before_at timestamptz, p_before_id uuid, p_limit integer
) RETURNS TABLE (task_id uuid, created_at timestamptz, display_state text, version bigint)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, ops, pg_temp AS $$
    SELECT t.task_id, t.created_at,
           CASE WHEN t.state = 'SUCCEEDED' THEN 'RESULT_VERIFICATION_REQUIRED' ELSE t.state::text END, t.version
      FROM ops.ops_read_scope AS s
      JOIN ops.ops_task AS t ON t.workspace_id = s.workspace_id AND t.owner_id = s.owner_id
      JOIN ops.ops_admission_gate AS g ON g.gate_id = 1
     WHERE s.scope_id = p_scope AND s.revoked_at IS NULL AND s.expires_at > statement_timestamp()
       AND g.mode <> 'RESTORE_QUARANTINED' AND NOT g.restore_gap
       AND (p_task IS NULL OR t.task_id = p_task)
       AND ((p_before_at IS NULL AND p_before_id IS NULL) OR
            (t.created_at, t.task_id) < (p_before_at, p_before_id))
       AND (SELECT count(*) FROM ops.ops_task_shop AS q WHERE q.task_id = t.task_id)
           BETWEEN (CASE WHEN t.task_owner_user_id IS NOT NULL THEN 1 ELSE 3 END) AND 3
       AND NOT EXISTS (SELECT FROM ops.ops_task_shop AS q WHERE q.task_id = t.task_id
                        AND NOT (q.shop_id = ANY(s.shops)))
     ORDER BY t.created_at DESC, t.task_id DESC
     LIMIT greatest(1, least(100, coalesce(p_limit, 20)));
$$;
