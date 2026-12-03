-- Leave opt-in marketing work for the existing pinned Docker worker profile.
-- Preserve FIFO within the tasks supported by the claiming execution profile.
CREATE OR REPLACE FUNCTION ops.claim_next_personal_task(p_epoch uuid,p_activation uuid,p_attempt uuid,p_generation uuid,
    p_permit uuid,p_scheduler uuid,p_worker uuid,p_storage ops.sha256)
RETURNS TABLE(task_id uuid,run_id uuid,attempt_id uuid,generation_id uuid,fence bigint,permit_id uuid,
    input_hash ops.sha256,input_binding jsonb,shop_ids numeric[],deadline_at timestamptz,expires_at timestamptz,user_id bigint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
DECLARE t ops.ops_task%ROWTYPE; slot ops.ops_dispatch_slot%ROWTYPE; expires timestamptz; next_fence bigint;
BEGIN
    PERFORM ops.authorize_execute(p_epoch,p_activation);
    IF p_activation IS NULL OR p_attempt IS NULL OR p_generation IS NULL OR p_permit IS NULL
       OR p_scheduler IS NULL OR p_worker IS NULL OR p_storage IS NULL THEN
        RAISE EXCEPTION 'CLAIM_ENVELOPE_INVALID' USING ERRCODE='22023';
    END IF;
    SELECT * INTO STRICT slot FROM ops.ops_dispatch_slot WHERE slot_id=1 FOR UPDATE;
    IF slot.current_generation_id IS NOT NULL THEN RAISE EXCEPTION 'SLOT_BUSY' USING ERRCODE='55000'; END IF;
    SELECT o.* INTO t FROM ops.ops_task o WHERE o.task_owner_user_id IS NOT NULL AND o.state='QUEUED'
        AND o.deadline_at>clock_timestamp()
        AND (NOT (o.input_binding ? 'marketingFixtureHash')
             OR p_storage=sha256(convert_to('merchant-docker-v50','UTF8')))
        ORDER BY o.queued_at,o.task_id LIMIT 1 FOR UPDATE;
    IF NOT FOUND THEN RETURN; END IF;
    expires := least(t.deadline_at,clock_timestamp()+interval '30 seconds');
    next_fence := ops.claim_task(p_epoch,p_activation,t.task_id,t.version,p_attempt,p_generation,p_permit,
        p_scheduler,p_worker,p_storage,expires);
    RETURN QUERY SELECT t.task_id,t.run_id,p_attempt,p_generation,next_fence,p_permit,t.input_binding_hash,t.input_binding,
        ARRAY(SELECT s.shop_id FROM ops.ops_task_shop s WHERE s.task_id=t.task_id ORDER BY s.ordinal),
        t.deadline_at,expires,t.task_owner_user_id;
END
$$;

CREATE FUNCTION ops.replay_personal_marketing_task(p_user bigint,p_key uuid,p_bytes bytea)
RETURNS uuid LANGUAGE plpgsql STABLE SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
DECLARE existing ops.ops_task%ROWTYPE;
BEGIN
    SELECT t.* INTO existing FROM ops.ops_task t
     WHERE t.actor_user_id=p_user AND t.task_owner_user_id=p_user
       AND t.owner_id=ops.merchant_compat_user(p_user) AND t.idem_key=p_key;
    IF NOT FOUND THEN RETURN NULL; END IF;
    IF existing.request_bytes IS DISTINCT FROM p_bytes THEN
        RAISE EXCEPTION 'IDEMPOTENCY_CONFLICT' USING ERRCODE='23505';
    END IF;
    IF NOT (existing.input_binding ? 'marketingFixtureHash') THEN RETURN NULL; END IF;
    RETURN existing.task_id;
END
$$;
REVOKE EXECUTE ON FUNCTION ops.replay_personal_marketing_task(bigint,uuid,bytea) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops.replay_personal_marketing_task(bigint,uuid,bytea) TO ops_personal_api_runtime;
