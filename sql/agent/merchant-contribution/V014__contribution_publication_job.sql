BEGIN;
CREATE TABLE contribution.financial_source (
    task_id uuid NOT NULL,
    run_id uuid NOT NULL,
    shop_id bigint NOT NULL CHECK(shop_id>0),
    actor_id bigint NOT NULL CHECK(actor_id>0),
    operating_dataset_hash text NOT NULL CHECK(operating_dataset_hash ~ '^[0-9a-f]{64}$'),
    dataset_hash text NOT NULL CHECK(dataset_hash ~ '^[0-9a-f]{64}$'),
    scope text NOT NULL CHECK(scope='SYNTHETIC_ONLY'),
    source_payload jsonb NOT NULL,
    PRIMARY KEY(task_id,shop_id),
    UNIQUE(task_id,run_id,shop_id,dataset_hash)
);
CREATE TRIGGER financial_source_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
ON contribution.financial_source FOR EACH STATEMENT EXECUTE FUNCTION contribution.reject_mutation();

CREATE TABLE contribution.contribution_publication_job (
    job_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id uuid NOT NULL,
    run_id uuid NOT NULL,
    shop_id bigint NOT NULL,
    report_hash text NOT NULL CHECK(report_hash ~ '^[0-9a-f]{64}$'),
    checkpoint_id uuid NOT NULL,
    generation_id uuid NOT NULL,
    dataset_hash text NOT NULL,
    fence_token bigint NOT NULL CHECK(fence_token>0),
    report_version bigint GENERATED ALWAYS AS (fence_token) STORED,
    state text NOT NULL DEFAULT 'DISCOVERED' CHECK(state IN
      ('DISCOVERED','BUILDING','READY','PUBLISHED','NEEDS_EVIDENCE','RETRYABLE_FAILURE','FAILED_FINAL')),
    attempt_count int NOT NULL DEFAULT 0 CHECK(attempt_count BETWEEN 0 AND 3),
    idempotency_key uuid NOT NULL UNIQUE DEFAULT gen_random_uuid(),
    lease_owner uuid,
    lease_until timestamptz,
    publication_id uuid REFERENCES contribution.contribution_ledger_publication(publication_id),
    error_code text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(task_id,shop_id),
    FOREIGN KEY(task_id,run_id,shop_id,dataset_hash)
        REFERENCES contribution.financial_source(task_id,run_id,shop_id,dataset_hash),
    CHECK((state IN ('BUILDING','READY'))=(lease_owner IS NOT NULL AND lease_until IS NOT NULL)),
    CHECK((state='PUBLISHED')=(publication_id IS NOT NULL))
);
CREATE INDEX contribution_jobs_claim ON contribution.contribution_publication_job(state,lease_until,created_at)
WHERE state IN ('DISCOVERED','BUILDING','READY','RETRYABLE_FAILURE');

CREATE FUNCTION contribution.guard_job_update() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,contribution AS $$
BEGIN
    IF ROW(NEW.job_id,NEW.task_id,NEW.run_id,NEW.shop_id,NEW.report_hash,NEW.checkpoint_id,NEW.generation_id,
           NEW.dataset_hash,NEW.fence_token,NEW.idempotency_key,NEW.created_at)
       IS DISTINCT FROM
       ROW(OLD.job_id,OLD.task_id,OLD.run_id,OLD.shop_id,OLD.report_hash,OLD.checkpoint_id,OLD.generation_id,
           OLD.dataset_hash,OLD.fence_token,OLD.idempotency_key,OLD.created_at) THEN
        RAISE EXCEPTION 'CONTRIBUTION_JOB_BINDING_IMMUTABLE' USING ERRCODE='55000';
    END IF;
    IF NOT (
         (OLD.state IN ('DISCOVERED','RETRYABLE_FAILURE') AND NEW.state='BUILDING' AND NEW.attempt_count=OLD.attempt_count+1) OR
         (OLD.state IN ('BUILDING','READY') AND OLD.lease_until<=clock_timestamp() AND NEW.state='BUILDING'
                                                    AND NEW.attempt_count=OLD.attempt_count+1) OR
         (OLD.state='BUILDING' AND NEW.state='READY' AND OLD.lease_owner=NEW.lease_owner
                                                    AND NEW.attempt_count=OLD.attempt_count) OR
         (OLD.state IN ('BUILDING','READY') AND NEW.state IN ('NEEDS_EVIDENCE','RETRYABLE_FAILURE','FAILED_FINAL')
                                                    AND NEW.attempt_count=OLD.attempt_count) OR
         (OLD.state='READY' AND NEW.state='PUBLISHED' AND NEW.attempt_count=OLD.attempt_count)
    ) THEN
        RAISE EXCEPTION 'CONTRIBUTION_JOB_TRANSITION_INVALID' USING ERRCODE='55000';
    END IF;
    IF NEW.state='PUBLISHED' AND NOT EXISTS (
        SELECT FROM contribution_ledger_publication p WHERE p.publication_id=NEW.publication_id
        AND p.task_id=NEW.task_id AND p.shop_id=NEW.shop_id AND p.idempotency_key=NEW.idempotency_key
        AND p.report_hash=NEW.report_hash AND p.checkpoint_id=NEW.checkpoint_id
        AND p.report_version=NEW.fence_token AND p.fence_token=NEW.fence_token
    ) THEN
        RAISE EXCEPTION 'CONTRIBUTION_JOB_RECEIPT_INVALID' USING ERRCODE='55000';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER contribution_job_transition BEFORE UPDATE ON contribution.contribution_publication_job
FOR EACH ROW EXECUTE FUNCTION contribution.guard_job_update();
REVOKE ALL ON ALL TABLES IN SCHEMA contribution FROM PUBLIC;
REVOKE ALL ON FUNCTION contribution.guard_job_update() FROM PUBLIC;
COMMIT;
