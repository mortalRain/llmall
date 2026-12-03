CREATE TABLE ops.ops_docker_worker (
    generation_id uuid PRIMARY KEY,
    attempt_id uuid NOT NULL,
    task_id uuid NOT NULL,
    run_id uuid NOT NULL,
    generation_epoch uuid NOT NULL,
    fence bigint NOT NULL,
    engine_id uuid NOT NULL,
    fixture_run varchar(40) NOT NULL CHECK (fixture_run ~ '^next49-[0-9]{8}-[0-9a-f]{8}$'),
    container_name varchar(120) NOT NULL UNIQUE,
    container_id varchar(64) UNIQUE CHECK (container_id ~ '^[a-f0-9]{64}$'),
    image_id varchar(71) NOT NULL CHECK (image_id ~ '^sha256:[a-f0-9]{64}$'),
    profile_hash ops.sha256 NOT NULL,
    state text NOT NULL CHECK (state IN ('CREATE_INTENT','CREATED','START_INTENT','STAGED','CLEANUP_PENDING','CLEANED','QUARANTINED')),
    outcome text NOT NULL CHECK (outcome IN ('UNDECIDED','UNKNOWN','PUBLISHED')),
    last_result text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (generation_id, attempt_id, fence) REFERENCES ops.ops_attempt_generation(generation_id,attempt_id,fence),
    FOREIGN KEY (attempt_id,task_id,run_id) REFERENCES ops.ops_attempt(attempt_id,task_id,run_id),
    CHECK (container_name = 'llmall-agent-' || fixture_run || '-' || generation_id::text),
    CHECK (state NOT IN ('CREATED','START_INTENT','STAGED','CLEANUP_PENDING','CLEANED') OR container_id IS NOT NULL),
    CHECK (state <> 'CLEANUP_PENDING' OR outcome = 'PUBLISHED')
);
CREATE INDEX ops_docker_worker_pending ON ops.ops_docker_worker(fixture_run,state,updated_at);
REVOKE ALL ON ops.ops_docker_worker FROM PUBLIC;

CREATE FUNCTION ops.register_docker_create(p_epoch uuid,p_activation uuid,p_task uuid,p_generation uuid,p_fence bigint,
    p_engine uuid,p_fixture varchar,p_image varchar,p_profile ops.sha256)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
DECLARE g ops.ops_attempt_generation;
BEGIN
    PERFORM ops.authorize_execute(p_epoch,p_activation);
    g := ops.lock_generation(p_epoch,p_task,p_generation,p_fence);
    IF g.generation_status <> 'OPEN' OR g.consumed_at IS NOT NULL OR g.expires_at <= clock_timestamp() THEN
        RAISE EXCEPTION 'DOCKER_CREATE_STALE' USING ERRCODE='55000';
    END IF;
    INSERT INTO ops.ops_docker_worker(generation_id,attempt_id,task_id,run_id,generation_epoch,fence,engine_id,
        fixture_run,container_name,image_id,profile_hash,state,outcome,last_result)
    SELECT g.generation_id,g.attempt_id,a.task_id,a.run_id,g.dispatch_epoch,g.fence,p_engine,p_fixture,
        'llmall-agent-'||p_fixture||'-'||g.generation_id,p_image,p_profile,'CREATE_INTENT','UNDECIDED','CREATE_REQUEST_ALLOWED'
    FROM ops.ops_attempt a WHERE a.attempt_id=g.attempt_id;
END
$$;

CREATE FUNCTION ops.record_docker_created(p_generation uuid,p_container varchar)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
BEGIN
    UPDATE ops.ops_docker_worker SET container_id=p_container,state='CREATED',
        last_result='CREATE_VERIFIED',updated_at=clock_timestamp()
    WHERE generation_id=p_generation AND state='CREATE_INTENT' AND container_id IS NULL;
    IF NOT FOUND THEN RAISE EXCEPTION 'DOCKER_CREATE_CAS' USING ERRCODE='55000'; END IF;
END
$$;

CREATE FUNCTION ops.consume_docker_start(p_epoch uuid,p_activation uuid,p_generation uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
DECLARE r ops.ops_docker_worker; g ops.ops_attempt_generation;
BEGIN
    PERFORM ops.authorize_execute(p_epoch,p_activation);
    SELECT * INTO STRICT r FROM ops.ops_docker_worker WHERE generation_id=p_generation;
    g := ops.lock_generation(r.generation_epoch,r.task_id,r.generation_id,r.fence);
    IF p_epoch IS DISTINCT FROM r.generation_epoch THEN
        RAISE EXCEPTION 'DOCKER_START_EPOCH_MISMATCH' USING ERRCODE='55000';
    END IF;
    UPDATE ops.ops_docker_worker SET state='START_INTENT',last_result='PERMIT_CONSUMED_START_INTENT',updated_at=clock_timestamp()
    WHERE generation_id=r.generation_id AND state='CREATED' AND container_id=r.container_id;
    IF NOT FOUND THEN RAISE EXCEPTION 'DOCKER_START_CAS' USING ERRCODE='55000'; END IF;
    PERFORM ops.consume_permit(p_epoch,p_activation,r.task_id,r.run_id,r.attempt_id,r.generation_id,r.fence,
        g.permit_id,'EXECUTE'::ops.permit_type,g.worker_boot_id,'agent-worker',
        ('docker:'||r.container_id)::varchar,g.input_hash,r.run_id::text,NULL,NULL);
END
$$;

CREATE FUNCTION ops.docker_stage_event() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
BEGIN
    UPDATE ops.ops_docker_worker SET state='STAGED',last_result='EXACT_CHECKPOINT_STAGED',updated_at=clock_timestamp()
    WHERE generation_id=NEW.generation_id AND task_id=NEW.task_id AND fence=NEW.fence AND state='START_INTENT'
        AND NEW.process_identity='docker:'||container_id;
    IF NOT FOUND AND EXISTS (SELECT FROM ops.ops_docker_worker WHERE generation_id=NEW.generation_id) THEN
        RAISE EXCEPTION 'DOCKER_STAGE_CAS' USING ERRCODE='55000';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER merchant_docker_stage AFTER INSERT ON ops.ops_merchant_report_staging
FOR EACH ROW EXECUTE FUNCTION ops.docker_stage_event();

CREATE FUNCTION ops.docker_publish_event() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
BEGIN
    UPDATE ops.ops_docker_worker SET state='CLEANUP_PENDING',outcome='PUBLISHED',
        last_result='PUBLICATION_COMMITTED_WITH_CLEANUP',updated_at=clock_timestamp()
    WHERE generation_id=NEW.generation_id AND task_id=NEW.task_id AND run_id=NEW.run_id
        AND fence=NEW.fence AND state='STAGED';
    IF NOT FOUND AND EXISTS (SELECT FROM ops.ops_docker_worker WHERE generation_id=NEW.generation_id) THEN
        RAISE EXCEPTION 'DOCKER_PUBLISH_CAS' USING ERRCODE='55000';
    END IF;
    RETURN NEW;
END
$$;
CREATE TRIGGER merchant_docker_publish AFTER INSERT ON ops.ops_task_result
FOR EACH ROW EXECUTE FUNCTION ops.docker_publish_event();

CREATE FUNCTION ops.lock_docker_recovery(p_fixture varchar,p_engine uuid)
RETURNS SETOF ops.ops_docker_worker
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
    SELECT r.* FROM ops.ops_docker_worker r
    JOIN ops.ops_attempt_generation g ON g.generation_id=r.generation_id
    JOIN ops.ops_admission_gate gate ON gate.gate_id=1
    JOIN ops.ops_dispatch_slot slot ON slot.slot_id=1
    WHERE r.fixture_run=p_fixture AND r.engine_id=p_engine
      AND (r.state='CLEANUP_PENDING' OR (
          r.state IN ('CREATE_INTENT','CREATED','START_INTENT','STAGED')
          AND slot.current_generation_id=r.generation_id AND gate.mode='NORMAL' AND NOT gate.restore_gap
          AND r.generation_epoch=gate.dispatch_epoch
          AND coalesce(g.lease_until,g.expires_at) <= clock_timestamp()
          AND (r.state <> 'STAGED' OR EXISTS (SELECT FROM ops.ops_task t WHERE t.task_id=r.task_id
                     AND (t.state IN ('UNKNOWN','CANCEL_REQUESTED') OR t.deadline_at <= clock_timestamp())))))
      AND (r.last_result NOT IN ('ABSENCE_UNPROVEN','ENGINE_UNAVAILABLE') OR r.updated_at <= clock_timestamp()-interval '1 second')
    ORDER BY (r.state='CLEANUP_PENDING') DESC,r.updated_at,r.generation_id
    LIMIT 1 FOR UPDATE OF r SKIP LOCKED
$$;

CREATE FUNCTION ops.finish_docker_recovery(p_generation uuid,p_expected text,p_container varchar,p_result text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
DECLARE r ops.ops_docker_worker; t ops.ops_task;
BEGIN
    SELECT * INTO STRICT r FROM ops.ops_docker_worker WHERE generation_id=p_generation FOR UPDATE;
    IF r.state IS DISTINCT FROM p_expected OR r.state NOT IN ('CREATE_INTENT','CREATED','START_INTENT','STAGED','CLEANUP_PENDING')
        OR (r.container_id IS NOT NULL AND r.container_id IS DISTINCT FROM p_container)
        OR p_result IS NULL OR p_result NOT IN ('ABSENCE_UNPROVEN','ENGINE_UNAVAILABLE','IDENTITY_CONFLICT','REMOVED','ABSENT_VERIFIED','ADOPTED')
        OR (p_result IN ('REMOVED','ABSENT_VERIFIED') AND p_container IS NULL)
        OR (p_result='ABSENT_VERIFIED' AND r.container_id IS NULL)
        OR (p_result='ADOPTED' AND (r.state<>'CREATE_INTENT' OR r.container_id IS NOT NULL OR p_container IS NULL)) THEN
        RAISE EXCEPTION 'DOCKER_RECOVERY_CAS' USING ERRCODE='55000';
    END IF;
    IF r.state <> 'CLEANUP_PENDING' AND p_result NOT IN ('ENGINE_UNAVAILABLE') THEN
        SELECT * INTO STRICT t FROM ops.ops_task WHERE task_id=r.task_id;
        IF t.state IN ('RUNNING','CANCEL_REQUESTED') THEN
            PERFORM ops.mark_unknown(r.generation_epoch,r.generation_epoch,r.task_id,t.version,r.generation_id,r.fence);
        ELSIF t.state <> 'UNKNOWN' THEN RAISE EXCEPTION 'DOCKER_RECOVERY_TASK_CHANGED' USING ERRCODE='55000';
        END IF;
    END IF;
    UPDATE ops.ops_docker_worker SET
        state=CASE WHEN p_result IN ('REMOVED','ABSENT_VERIFIED') THEN 'CLEANED'
                   WHEN p_result='IDENTITY_CONFLICT' THEN 'QUARANTINED'
                   WHEN p_result='ADOPTED' THEN 'CREATED' ELSE r.state END,
        outcome=CASE WHEN r.state<>'CLEANUP_PENDING' AND p_result<>'ENGINE_UNAVAILABLE' THEN 'UNKNOWN' ELSE r.outcome END,
        container_id=CASE WHEN p_result IN ('REMOVED','ADOPTED') THEN p_container ELSE r.container_id END,
        last_result=p_result,updated_at=clock_timestamp()
    WHERE generation_id=p_generation;
END
$$;

REVOKE EXECUTE ON FUNCTION ops.register_docker_create(uuid,uuid,uuid,uuid,bigint,uuid,varchar,varchar,ops.sha256),
    ops.record_docker_created(uuid,varchar),ops.consume_docker_start(uuid,uuid,uuid),ops.docker_stage_event(),
    ops.docker_publish_event(),ops.lock_docker_recovery(varchar,uuid),ops.finish_docker_recovery(uuid,text,varchar,text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops.register_docker_create(uuid,uuid,uuid,uuid,bigint,uuid,varchar,varchar,ops.sha256),
    ops.record_docker_created(uuid,varchar),ops.consume_docker_start(uuid,uuid,uuid) TO ops_supervisor_runtime;
GRANT EXECUTE ON FUNCTION ops.lock_docker_recovery(varchar,uuid),ops.finish_docker_recovery(uuid,text,varchar,text)
    TO ops_recovery_runtime;
