ALTER TYPE ops.approval_action ADD VALUE 'DOCKER_TERMINALIZE_UNSTARTED';

-- Permit the new fixture prefix without altering the name or identity contract of existing registrations.
ALTER TABLE ops.ops_docker_worker DROP CONSTRAINT ops_docker_worker_fixture_run_check;
ALTER TABLE ops.ops_docker_worker ADD CHECK (fixture_run ~ '^next(49|50)-[0-9]{8}-[0-9a-f]{8}$');

CREATE TABLE ops.ops_docker_unstarted_receipt (
    generation_id uuid PRIMARY KEY REFERENCES ops.ops_docker_worker(generation_id),
    proof_hash ops.sha256 NOT NULL UNIQUE,
    observed_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
REVOKE ALL ON ops.ops_docker_unstarted_receipt FROM PUBLIC;
CREATE TRIGGER docker_unstarted_receipt_immutable
BEFORE UPDATE OR DELETE OR TRUNCATE ON ops.ops_docker_unstarted_receipt
FOR EACH STATEMENT EXECUTE FUNCTION ops.reject_mutation();

CREATE FUNCTION ops.record_docker_recovery_observation(
    p_generation uuid,p_expected text,p_container varchar,p_result text
) RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
DECLARE r ops.ops_docker_worker; g ops.ops_attempt_generation;
BEGIN
    IF p_result IS DISTINCT FROM 'REMOVED_UNSTARTED' THEN
        PERFORM ops.finish_docker_recovery(p_generation,p_expected,p_container,p_result);
        RETURN;
    END IF;
    SELECT * INTO STRICT r FROM ops.ops_docker_worker WHERE generation_id=p_generation FOR UPDATE;
    SELECT * INTO STRICT g FROM ops.ops_attempt_generation WHERE generation_id=p_generation;
    IF r.state <> 'CREATED' OR p_expected IS DISTINCT FROM 'CREATED' OR r.container_id IS NULL
       OR r.container_id IS DISTINCT FROM p_container OR g.consumed_at IS NOT NULL
       OR g.generation_status <> 'OPEN' OR g.process_identity IS NOT NULL THEN
        RAISE EXCEPTION 'UNSTARTED_OBSERVATION_INELIGIBLE' USING ERRCODE='55000';
    END IF;
    PERFORM ops.finish_docker_recovery(p_generation,p_expected,p_container,'REMOVED');
    INSERT INTO ops.ops_docker_unstarted_receipt(generation_id,proof_hash)
    VALUES(r.generation_id,ops.command_digest(jsonb_build_array(
        'DOCKER_EXACT_CREATED_ZERO_START_NONFORCE_REMOVED_V1',r.engine_id,r.fixture_run,r.container_name,
        r.container_id,r.image_id,encode(r.profile_hash,'hex'),r.task_id,r.run_id,r.attempt_id,
        r.generation_epoch,r.generation_id,r.fence,g.permit_id)));
END
$$;

CREATE FUNCTION ops.read_docker_reconciliation(p_task uuid,p_generation uuid)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
    SELECT jsonb_build_object('task',t.task_id,'result',t.state,'version',t.version,
        'generation',g.generation_id,'generationEpoch',g.dispatch_epoch,'fence',g.fence,
        'controlEpoch',gate.dispatch_epoch,'mode',gate.mode,'restoreGap',gate.restore_gap,
        'holdsSlot',slot.current_generation_id=g.generation_id,'consumed',g.consumed_at IS NOT NULL,
        'resource',r.state,'operation',r.last_result,'containerId',r.container_id,'engine',r.engine_id,
        'proof',encode(e.proof_hash,'hex'),
        'approvalCommand',CASE WHEN e.proof_hash IS NOT NULL AND t.state='UNKNOWN' AND r.state='CLEANED'
            AND slot.current_generation_id=g.generation_id AND g.dispatch_epoch=gate.dispatch_epoch
            AND gate.mode='NORMAL' AND NOT gate.restore_gap AND g.consumed_at IS NULL
            THEN jsonb_build_array('DOCKER_TERMINALIZE_UNSTARTED_V1',gate.dispatch_epoch,t.task_id,
                g.generation_id,g.fence,t.version,encode(e.proof_hash,'hex')) END)
    FROM ops.ops_task t JOIN ops.ops_attempt a USING(task_id)
    JOIN ops.ops_attempt_generation g USING(attempt_id)
    CROSS JOIN ops.ops_admission_gate gate CROSS JOIN ops.ops_dispatch_slot slot
    LEFT JOIN ops.ops_docker_worker r ON r.generation_id=g.generation_id
    LEFT JOIN ops.ops_docker_unstarted_receipt e ON e.generation_id=g.generation_id
    WHERE t.task_id=p_task AND g.generation_id=p_generation AND gate.gate_id=1 AND slot.slot_id=1
      AND (r.generation_id IS NOT NULL OR a.storage_identity_hash=sha256(convert_to('merchant-docker-v50','UTF8')))
$$;

CREATE FUNCTION ops.terminalize_docker_unstarted(p_control_epoch uuid,p_generation_epoch uuid,p_task uuid,
    p_generation uuid,p_fence bigint,p_version bigint,p_approval ops.sha256)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
DECLARE gate ops.ops_admission_gate; g ops.ops_attempt_generation; t ops.ops_task; scope jsonb; proof ops.sha256;
BEGIN
    IF NOT pg_try_advisory_xact_lock(hashtextextended('merchant-docker:'||p_generation::text,0)) THEN
        RAISE EXCEPTION 'DOCKER_RECONCILIATION_BUSY' USING ERRCODE='55000';
    END IF;
    gate := ops.control_scope(p_control_epoch);
    IF gate.mode <> 'NORMAL' OR gate.restore_gap OR p_control_epoch IS DISTINCT FROM p_generation_epoch THEN
        RAISE EXCEPTION 'DOCKER_TERMINATION_GATE' USING ERRCODE='55000';
    END IF;
    g := ops.lock_generation(p_generation_epoch,p_task,p_generation,p_fence);
    SELECT * INTO STRICT t FROM ops.ops_task WHERE task_id=p_task;
    scope := ops.read_docker_reconciliation(p_task,p_generation);
    IF t.version IS DISTINCT FROM p_version OR g.generation_status <> 'OPEN'
       OR g.process_identity IS NOT NULL OR g.consumed_at IS NOT NULL
       OR jsonb_typeof(scope->'approvalCommand') IS DISTINCT FROM 'array'
       OR EXISTS (SELECT FROM ops.ops_merchant_report_staging WHERE task_id=p_task)
       OR EXISTS (SELECT FROM ops.ops_task_result WHERE task_id=p_task) THEN
        RAISE EXCEPTION 'DOCKER_TERMINATION_EVIDENCE_REQUIRED' USING ERRCODE='55000';
    END IF;
    proof := decode(scope->>'proof','hex');
    PERFORM ops.take_approval('DOCKER_TERMINALIZE_UNSTARTED',p_approval,scope->'approvalCommand');
    PERFORM ops.close_unconsumed(p_control_epoch,p_generation_epoch,p_task,p_generation,p_fence,proof);
    PERFORM ops.terminalize_attempt(p_control_epoch,p_generation_epoch,p_task,p_version,p_generation,p_fence,
        'FAILED','DOCKER_PRESTART_FAILURE_VERIFIED','NOT_CONSUMED',proof,
        ops.command_digest(jsonb_build_array('PERMIT_NOT_CONSUMED',g.permit_id,encode(proof,'hex'))),
        ops.command_digest(jsonb_build_array('NO_WORKER_EFFECTS_PRESTART',encode(proof,'hex'))),
        ops.command_digest(jsonb_build_array('NO_NATIVE_EXECUTION_PRESTART',encode(proof,'hex'))),
        ops.command_digest(jsonb_build_array('NO_STAGED_OR_PUBLISHED_REPORT',p_task,encode(proof,'hex'))),p_approval);
END
$$;

CREATE FUNCTION ops.enforce_docker_terminal_approval() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
DECLARE g ops.ops_attempt_generation; e ops.ops_docker_unstarted_receipt; a ops.ops_attempt;
BEGIN
    IF OLD.state IS NOT DISTINCT FROM NEW.state OR NEW.state NOT IN ('FAILED','CANCELLED') THEN RETURN NEW; END IF;
    SELECT attempt.* INTO a FROM ops.ops_attempt attempt JOIN ops.ops_dispatch_slot s
        ON s.current_attempt_id=attempt.attempt_id WHERE s.slot_id=1 AND attempt.task_id=NEW.task_id;
    IF NOT FOUND THEN RETURN NEW; END IF;
    SELECT generation.* INTO STRICT g FROM ops.ops_attempt_generation generation JOIN ops.ops_dispatch_slot s
        ON s.current_generation_id=generation.generation_id WHERE s.slot_id=1;
    IF a.storage_identity_hash <> sha256(convert_to('merchant-docker-v50','UTF8'))
       AND NOT EXISTS (SELECT FROM ops.ops_docker_worker WHERE generation_id=g.generation_id) THEN RETURN NEW; END IF;
    SELECT * INTO e FROM ops.ops_docker_unstarted_receipt WHERE generation_id=g.generation_id;
    IF OLD.state <> 'UNKNOWN' OR NEW.state <> 'FAILED' OR e.proof_hash IS NULL OR g.consumed_at IS NOT NULL
       OR g.generation_status <> 'CLOSED' OR g.termination_proof_hash IS DISTINCT FROM e.proof_hash
       OR NOT EXISTS (SELECT FROM ops.ops_action_approval approval
           WHERE approval.approval_hash=a.terminal_receipt_hash
             AND approval.action='DOCKER_TERMINALIZE_UNSTARTED' AND approval.consumer_role=session_user
             AND approval.consumed_xid=pg_current_xact_id()
             AND approval.command_hash=ops.command_digest(jsonb_build_array('DOCKER_TERMINALIZE_UNSTARTED_V1',
                 g.dispatch_epoch,NEW.task_id,g.generation_id,g.fence,OLD.version,encode(e.proof_hash,'hex')))) THEN
        RAISE EXCEPTION 'DOCKER_TERMINATION_APPROVAL_REQUIRED' USING ERRCODE='55000';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER enforce_docker_terminal_approval BEFORE UPDATE ON ops.ops_task
FOR EACH ROW EXECUTE FUNCTION ops.enforce_docker_terminal_approval();

REVOKE EXECUTE ON FUNCTION ops.record_docker_recovery_observation(uuid,text,varchar,text),
    ops.read_docker_reconciliation(uuid,uuid),ops.terminalize_docker_unstarted(uuid,uuid,uuid,uuid,bigint,bigint,ops.sha256),
    ops.enforce_docker_terminal_approval() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops.read_docker_reconciliation(uuid,uuid) TO ops_approval_issuer,ops_recovery_runtime;
GRANT EXECUTE ON FUNCTION ops.record_docker_recovery_observation(uuid,text,varchar,text),
    ops.terminalize_docker_unstarted(uuid,uuid,uuid,uuid,bigint,bigint,ops.sha256) TO ops_recovery_runtime;
