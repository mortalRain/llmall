-- The reserved legacy routing code is structural only, not a Workspace business entity.
-- Historical UUID-based functions and roles remain compatible.
ALTER TABLE ops.ops_task ADD COLUMN actor_user_id bigint, ADD COLUMN task_owner_user_id bigint;
ALTER TABLE ops.ops_task ADD CONSTRAINT merchant_same_business_user CHECK (
    (actor_user_id IS NULL AND task_owner_user_id IS NULL) OR (
      actor_user_id IS NOT NULL AND actor_user_id > 0 AND task_owner_user_id IS NOT NULL
      AND actor_user_id = task_owner_user_id AND workspace_id='00000000-0000-0000-0000-000000000038'
    )
);
CREATE INDEX ops_personal_task_owner ON ops.ops_task (task_owner_user_id,created_at DESC,task_id DESC)
    WHERE task_owner_user_id IS NOT NULL;

CREATE FUNCTION ops.merchant_compat_user(p_user bigint) RETURNS uuid
LANGUAGE sql IMMUTABLE STRICT SET search_path=pg_catalog,ops,pg_temp AS $$
    SELECT ('03800000-0000-0000-' || left(lpad(to_hex(p_user),16,'0'),4)
             || '-' || right(lpad(to_hex(p_user),16,'0'),12))::uuid
$$;

CREATE FUNCTION ops.admit_personal_task(p_user bigint,p_task uuid,p_run uuid,p_idem uuid,
    p_request ops.sha256,p_bytes bytea,p_auth ops.sha256,p_input ops.sha256,p_binding jsonb,
    p_shops numeric[],p_deadline timestamptz) RETURNS uuid
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
DECLARE
    id uuid;
    account uuid;
BEGIN
    IF p_user IS NULL OR p_user<=0 THEN RAISE EXCEPTION 'BUSINESS_USER_REQUIRED' USING ERRCODE='22023'; END IF;
    account := ops.merchant_compat_user(p_user);
    id := ops.admit_task(p_task,p_run,'00000000-0000-0000-0000-000000000038',account,account,p_idem,
        p_request,p_bytes,p_auth,p_input,p_binding,p_shops,p_deadline);
    IF id=p_task THEN
        UPDATE ops.ops_task SET actor_user_id=p_user,task_owner_user_id=p_user
          WHERE task_id=id AND actor_user_id IS NULL AND task_owner_user_id IS NULL;
    END IF;
    IF NOT EXISTS (SELECT FROM ops.ops_task WHERE task_id=id AND actor_user_id=p_user AND task_owner_user_id=p_user) THEN
        RAISE EXCEPTION 'PERSONAL_BINDING_COLLISION' USING ERRCODE='55000';
    END IF;
    RETURN id;
END
$$;

CREATE FUNCTION ops.grant_personal_scope(p_scope uuid,p_user bigint,p_shops numeric[],p_expiry timestamptz)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
BEGIN
    IF p_user IS NULL OR p_user<=0 THEN RAISE EXCEPTION 'BUSINESS_USER_REQUIRED' USING ERRCODE='22023'; END IF;
    PERFORM ops.grant_read_scope(p_scope,'00000000-0000-0000-0000-000000000038',
        ops.merchant_compat_user(p_user),p_shops,p_expiry);
END
$$;

CREATE TABLE ops.ops_merchant_report_staging (
    task_id uuid PRIMARY KEY REFERENCES ops.ops_task(task_id),
    generation_id uuid NOT NULL UNIQUE REFERENCES ops.ops_attempt_generation(generation_id),
    fence bigint NOT NULL CHECK(fence>0),
    worker_id uuid NOT NULL,
    process_identity varchar(160) NOT NULL,
    process_proof ops.sha256 NOT NULL,
    checkpoint_id varchar(200) NOT NULL,
    report bytea NOT NULL CHECK(octet_length(report) BETWEEN 2 AND 262144),
    report_hash ops.sha256 NOT NULL CHECK(report_hash=sha256(report)),
    evidence_hash ops.sha256 NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TRIGGER merchant_completion_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON ops.ops_merchant_report_staging
FOR EACH STATEMENT EXECUTE FUNCTION ops.reject_mutation();

CREATE FUNCTION ops.read_personal_tasks(p_scope uuid,p_task uuid,p_before_at timestamptz,p_before_id uuid,p_limit int)
RETURNS TABLE(task_id uuid,created_at timestamptz,display_state text,version bigint,report jsonb)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
    SELECT v.task_id,v.created_at,
           CASE WHEN v.display_state='RESULT_VERIFICATION_REQUIRED' AND r.task_id IS NOT NULL
                THEN 'SUCCEEDED' ELSE v.display_state END,v.version,
           CASE WHEN p_task IS NOT NULL AND v.display_state='RESULT_VERIFICATION_REQUIRED' AND r.task_id IS NOT NULL
                THEN convert_from(s.report,'UTF8')::jsonb ELSE NULL END
      FROM ops.read_tenant_tasks(p_scope,p_task,p_before_at,p_before_id,p_limit) AS v
      JOIN ops.ops_task t ON t.task_id=v.task_id AND t.task_owner_user_id IS NOT NULL
      JOIN ops.ops_read_scope q ON q.scope_id=p_scope AND q.workspace_id='00000000-0000-0000-0000-000000000038'
        AND q.owner_id=ops.merchant_compat_user(t.task_owner_user_id)
      LEFT JOIN ops.ops_merchant_report_staging s ON s.task_id=v.task_id
      LEFT JOIN ops.ops_task_result r ON r.task_id=s.task_id AND r.generation_id=s.generation_id
          AND r.fence=s.fence AND r.artifact_hash=s.report_hash
     ORDER BY v.created_at DESC,v.task_id DESC
$$;

CREATE FUNCTION ops.cancel_personal_task(p_user bigint,p_task uuid) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
DECLARE gate ops.ops_admission_gate%ROWTYPE; t ops.ops_task%ROWTYPE; slot ops.ops_dispatch_slot%ROWTYPE;
    g ops.ops_attempt_generation%ROWTYPE;
BEGIN
    SELECT * INTO STRICT gate FROM ops.ops_admission_gate WHERE gate_id=1 FOR SHARE;
    SELECT * INTO STRICT slot FROM ops.ops_dispatch_slot WHERE slot_id=1 FOR UPDATE;
    SELECT * INTO t FROM ops.ops_task WHERE task_id=p_task AND task_owner_user_id=p_user FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'PERSONAL_TASK_NOT_FOUND' USING ERRCODE='02000'; END IF;
    IF gate.restore_gap OR gate.mode='RESTORE_QUARANTINED' THEN
        RAISE EXCEPTION 'ADMISSION_QUARANTINED' USING ERRCODE='55000';
    END IF;
    IF t.state='QUEUED' THEN
        PERFORM ops.terminalize_queued(gate.dispatch_epoch,p_task,t.version,'CANCELLED','PERSONAL_QUEUED_CANCEL',
          ops.command_digest(jsonb_build_array('USER_CANCEL',p_user,p_task)));
        RETURN 'CANCELLED';
    ELSIF t.state='RUNNING' THEN
        SELECT z.* INTO STRICT g FROM ops.ops_attempt_generation z JOIN ops.ops_attempt a ON a.attempt_id=z.attempt_id
          WHERE z.generation_id=slot.current_generation_id AND a.task_id=p_task;
        PERFORM ops.request_cancel(gate.dispatch_epoch,g.dispatch_epoch,p_task,t.version,g.generation_id,g.fence);
        RETURN 'CANCEL_REQUESTED';
    END IF;
    RETURN t.state::text;
END
$$;

CREATE FUNCTION ops.claim_next_personal_task(p_epoch uuid,p_activation uuid,p_attempt uuid,p_generation uuid,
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
        AND o.deadline_at>clock_timestamp() ORDER BY o.queued_at,o.task_id LIMIT 1 FOR UPDATE;
    IF NOT FOUND THEN RETURN; END IF;
    expires := least(t.deadline_at,clock_timestamp()+interval '30 seconds');
    next_fence := ops.claim_task(p_epoch,p_activation,t.task_id,t.version,p_attempt,p_generation,p_permit,
        p_scheduler,p_worker,p_storage,expires);
    RETURN QUERY SELECT t.task_id,t.run_id,p_attempt,p_generation,next_fence,p_permit,t.input_binding_hash,t.input_binding,
        ARRAY(SELECT s.shop_id FROM ops.ops_task_shop s WHERE s.task_id=t.task_id ORDER BY s.ordinal),
        t.deadline_at,expires,t.task_owner_user_id;
END
$$;

CREATE FUNCTION ops.stage_personal_report(p_epoch uuid,p_activation uuid,p_task uuid,p_generation uuid,p_fence bigint,
    p_worker uuid,p_process varchar,p_proof ops.sha256,p_checkpoint varchar,p_report bytea,p_evidence ops.sha256)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
DECLARE g ops.ops_attempt_generation%ROWTYPE;
BEGIN
    PERFORM ops.authorize_execute(p_epoch,p_activation);
    g := ops.lock_generation(p_epoch,p_task,p_generation,p_fence);
    IF g.generation_status<>'ACTIVE' OR g.permit_type<>'EXECUTE' OR g.consumed_at IS NULL
      OR g.worker_boot_id IS DISTINCT FROM p_worker OR g.process_identity IS DISTINCT FROM p_process
      OR p_checkpoint IS NULL OR length(p_checkpoint) NOT BETWEEN 1 AND 200
      OR jsonb_typeof(convert_from(p_report,'UTF8')::jsonb) IS DISTINCT FROM 'object'
      OR NOT EXISTS (SELECT FROM ops.ops_task WHERE task_id=p_task AND state='RUNNING'
                     AND task_owner_user_id IS NOT NULL AND deadline_at>clock_timestamp()) THEN
        RAISE EXCEPTION 'PERSONAL_REPORT_INELIGIBLE' USING ERRCODE='55000';
    END IF;
    INSERT INTO ops.ops_merchant_report_staging(task_id,generation_id,fence,worker_id,process_identity,process_proof,
        checkpoint_id,report,report_hash,evidence_hash)
    VALUES(p_task,p_generation,p_fence,p_worker,p_process,p_proof,p_checkpoint,p_report,sha256(p_report),p_evidence);
END
$$;

CREATE FUNCTION ops.read_staged_personal_report()
RETURNS TABLE(task_id uuid,run_id uuid,generation_id uuid,fence bigint,worker_id uuid,process_identity varchar,
             checkpoint_id varchar,report_hash bytea,evidence_hash bytea,process_proof bytea)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
    SELECT s.task_id,t.run_id,s.generation_id,s.fence,s.worker_id,s.process_identity,s.checkpoint_id,
           s.report_hash,s.evidence_hash,s.process_proof
    FROM ops.ops_merchant_report_staging s JOIN ops.ops_task t ON t.task_id=s.task_id
    JOIN ops.ops_dispatch_slot d ON d.current_generation_id=s.generation_id
    WHERE t.state='RUNNING'
$$;

-- Recovery must compare the separately acquired checkpoint and process receipts before invoking.
CREATE FUNCTION ops.publish_personal_report(p_epoch uuid,p_activation uuid,p_task uuid,p_generation uuid,p_fence bigint,
        p_observed ops.sha256,p_checkpoint varchar,p_process_proof ops.sha256)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
DECLARE s ops.ops_merchant_report_staging%ROWTYPE; t ops.ops_task%ROWTYPE; g ops.ops_attempt_generation%ROWTYPE;
    receipt ops.sha256;
BEGIN
    PERFORM ops.authorize_execute(p_epoch,p_activation);
    g := ops.lock_generation(p_epoch,p_task,p_generation,p_fence);
    SELECT * INTO STRICT s FROM ops.ops_merchant_report_staging WHERE task_id=p_task;
    SELECT * INTO STRICT t FROM ops.ops_task WHERE task_id=p_task;
    IF t.state<>'RUNNING' OR t.task_owner_user_id IS NULL OR t.deadline_at<=clock_timestamp()
      OR g.generation_status<>'ACTIVE' OR g.worker_boot_id IS DISTINCT FROM s.worker_id
      OR s.generation_id IS DISTINCT FROM p_generation OR s.fence IS DISTINCT FROM p_fence
      OR s.checkpoint_id IS DISTINCT FROM p_checkpoint OR s.report_hash IS DISTINCT FROM p_observed
      OR s.process_proof IS DISTINCT FROM p_process_proof THEN
        RAISE EXCEPTION 'PERSONAL_PUBLICATION_UNVERIFIED' USING ERRCODE='55000';
    END IF;
    receipt := ops.command_digest(jsonb_build_array('PERSONAL_REPORT_V1',p_task,p_generation,p_fence,
        p_checkpoint,encode(p_observed,'hex'),encode(p_process_proof,'hex'),encode(s.evidence_hash,'hex')));
    -- A non-null portfolio anchor in V001 enables special recovery. This vertical slice does not create one.
    PERFORM ops.record_quiescence(p_epoch,p_epoch,p_task,p_generation,p_fence,p_process_proof,NULL,NULL,NULL);
    RETURN ops.publish_verified(p_epoch,p_activation,p_task,t.version,p_generation,p_fence,p_task,t.input_binding_hash,
        t.request_hash,s.evidence_hash,s.report_hash,s.report_hash,p_observed,
        'merchant-report-'||p_task::text,1,octet_length(s.report),receipt);
END
$$;

-- DBA creates NOINHERIT LOGIN ops_personal_api_runtime without role memberships and grants CONNECT separately.
REVOKE ALL ON TABLE ops.ops_merchant_report_staging FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION ops.merchant_compat_user(bigint),
    ops.admit_personal_task(bigint,uuid,uuid,uuid,ops.sha256,bytea,ops.sha256,ops.sha256,jsonb,numeric[],timestamptz),
    ops.grant_personal_scope(uuid,bigint,numeric[],timestamptz),
    ops.read_personal_tasks(uuid,uuid,timestamptz,uuid,int),ops.cancel_personal_task(bigint,uuid),
    ops.claim_next_personal_task(uuid,uuid,uuid,uuid,uuid,uuid,uuid,ops.sha256),
    ops.stage_personal_report(uuid,uuid,uuid,uuid,bigint,uuid,varchar,ops.sha256,varchar,bytea,ops.sha256),
    ops.read_staged_personal_report(),ops.publish_personal_report(uuid,uuid,uuid,uuid,bigint,ops.sha256,varchar,ops.sha256) FROM PUBLIC;
GRANT USAGE ON SCHEMA ops TO ops_personal_api_runtime;
GRANT EXECUTE ON FUNCTION
  ops.admit_personal_task(bigint,uuid,uuid,uuid,ops.sha256,bytea,ops.sha256,ops.sha256,jsonb,numeric[],timestamptz),
  ops.cancel_personal_task(bigint,uuid) TO ops_personal_api_runtime;
GRANT EXECUTE ON FUNCTION ops.grant_personal_scope(uuid,bigint,numeric[],timestamptz) TO ops_scope_issuer;
GRANT EXECUTE ON FUNCTION ops.read_personal_tasks(uuid,uuid,timestamptz,uuid,int) TO ops_tenant_reader;
GRANT EXECUTE ON FUNCTION ops.claim_next_personal_task(uuid,uuid,uuid,uuid,uuid,uuid,uuid,ops.sha256),
  ops.stage_personal_report(uuid,uuid,uuid,uuid,bigint,uuid,varchar,ops.sha256,varchar,bytea,ops.sha256) TO ops_supervisor_runtime;
GRANT EXECUTE ON FUNCTION ops.read_staged_personal_report(),
  ops.publish_personal_report(uuid,uuid,uuid,uuid,bigint,ops.sha256,varchar,ops.sha256) TO ops_recovery_runtime;
