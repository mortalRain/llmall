BEGIN;
CREATE SCHEMA contribution;
CREATE TABLE contribution.contribution_ledger_publication (
    publication_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id uuid NOT NULL,
    shop_id bigint NOT NULL CHECK (shop_id > 0),
    report_hash text NOT NULL CHECK (report_hash ~ '^[0-9a-f]{64}$'),
    checkpoint_id uuid NOT NULL,
    report_version bigint NOT NULL CHECK (report_version > 0),
    review_version bigint NOT NULL CHECK (review_version >= 0),
    review_hash text NOT NULL CHECK (review_hash ~ '^[0-9a-f]{64}$'),
    ledger_version text NOT NULL CHECK (ledger_version = 'merchant-contribution-ledger.v1'),
    ledger_hash text NOT NULL CHECK (ledger_hash ~ '^[0-9a-f]{64}$'),
    source_ledger_report_hash text NOT NULL CHECK (source_ledger_report_hash ~ '^[0-9a-f]{64}$'),
    source_ledger_checkpoint_id text NOT NULL CHECK (length(source_ledger_checkpoint_id) BETWEEN 1 AND 200),
    scope text NOT NULL CHECK (scope = 'SYNTHETIC_ONLY'),
    payload_canonical bytea NOT NULL CHECK (octet_length(payload_canonical) BETWEEN 2 AND 16000000),
    payload_hash text NOT NULL CHECK (payload_hash = encode(sha256(payload_canonical),'hex')),
    publication_generation bigint NOT NULL CHECK (publication_generation > 0),
    fence_token bigint NOT NULL CHECK (fence_token > 0),
    idempotency_key uuid NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (task_id, shop_id, ledger_version),
    UNIQUE (publication_id, shop_id, task_id, report_hash, checkpoint_id, report_version, publication_generation, fence_token)
);
CREATE TABLE contribution.contribution_current_pointer (
    shop_id bigint PRIMARY KEY,
    task_id uuid NOT NULL,
    publication_id uuid NOT NULL,
    report_hash text NOT NULL,
    checkpoint_id uuid NOT NULL,
    report_version bigint NOT NULL,
    publication_generation bigint NOT NULL,
    fence_token bigint NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (publication_id, shop_id, task_id, report_hash, checkpoint_id, report_version, publication_generation, fence_token)
        REFERENCES contribution.contribution_ledger_publication
        (publication_id, shop_id, task_id, report_hash, checkpoint_id, report_version, publication_generation, fence_token)
);
CREATE TABLE contribution.contribution_publication_event (
    event_id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    publication_id uuid REFERENCES contribution.contribution_ledger_publication(publication_id),
    event_type text NOT NULL CHECK (event_type IN
        ('PUBLICATION_CREATED','PUBLICATION_REPLAYED','CURRENT_POINTER_ADVANCED','PUBLICATION_REJECTED')),
    idempotency_key uuid NOT NULL,
    payload_hash text NOT NULL CHECK (payload_hash ~ '^[0-9a-f]{64}$'),
    actor_type text NOT NULL CHECK (actor_type = 'INTERNAL_SYNTHETIC'),
    source_task_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK (event_type = 'PUBLICATION_REJECTED' OR publication_id IS NOT NULL)
);

CREATE FUNCTION contribution.reject_mutation() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    RAISE EXCEPTION 'CONTRIBUTION_IMMUTABLE' USING ERRCODE='55000';
END $$;
CREATE TRIGGER ledger_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
ON contribution.contribution_ledger_publication FOR EACH STATEMENT EXECUTE FUNCTION contribution.reject_mutation();
CREATE TRIGGER audit_immutable BEFORE UPDATE OR DELETE OR TRUNCATE
ON contribution.contribution_publication_event FOR EACH STATEMENT EXECUTE FUNCTION contribution.reject_mutation();

CREATE FUNCTION contribution.require_pointer_advance() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog AS $$
BEGIN
    IF NEW.shop_id IS DISTINCT FROM OLD.shop_id OR NEW.report_version <= OLD.report_version
       OR NEW.publication_generation <= OLD.publication_generation OR NEW.fence_token <= OLD.fence_token THEN
        RAISE EXCEPTION 'CONTRIBUTION_POINTER_REGRESSION' USING ERRCODE='55000';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER pointer_monotonic BEFORE UPDATE ON contribution.contribution_current_pointer
FOR EACH ROW EXECUTE FUNCTION contribution.require_pointer_advance();
CREATE TRIGGER pointer_no_delete BEFORE DELETE OR TRUNCATE ON contribution.contribution_current_pointer
FOR EACH STATEMENT EXECUTE FUNCTION contribution.reject_mutation();

CREATE FUNCTION contribution.publish(
    p_task uuid,p_shop bigint,p_report text,p_checkpoint uuid,p_version bigint,p_review bigint,p_review_hash text,
    p_ledger_hash text,p_source_hash text,p_source_checkpoint text,p_payload bytea,p_payload_hash text,
    p_generation bigint,p_fence bigint,p_key uuid
) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,contribution AS $$
DECLARE
    prior contribution_ledger_publication;
    current_pointer contribution_current_pointer;
    body jsonb;
    reason text;
BEGIN
    IF p_payload_hash IS DISTINCT FROM encode(sha256(p_payload),'hex') OR
       octet_length(p_payload) NOT BETWEEN 2 AND 16000000 THEN
        RAISE EXCEPTION 'CONTRIBUTION_PAYLOAD_DIGEST_MISMATCH' USING ERRCODE='22023';
    END IF;
    body := convert_from(p_payload,'UTF8')::jsonb;
    IF body->>'scope' IS DISTINCT FROM 'SYNTHETIC_ONLY'
        OR body->>'contractVersion' IS DISTINCT FROM 'merchant-contribution-ledger.v1'
        OR body#>>'{binding,shopId}' IS DISTINCT FROM p_shop::text
        OR body#>>'{binding,reportHash}' IS DISTINCT FROM p_source_hash
        OR body#>>'{binding,checkpointId}' IS DISTINCT FROM p_source_checkpoint
        OR body->>'ledgerHash' IS DISTINCT FROM p_ledger_hash THEN
        RAISE EXCEPTION 'CONTRIBUTION_LEDGER_BINDING_INVALID' USING ERRCODE='22023';
    END IF;
    -- Separate lock namespaces make both lock order and scope explicit.
    PERFORM pg_advisory_xact_lock(813,hashtext(p_key::text));
    PERFORM pg_advisory_xact_lock(814,hashtext(p_shop::text));
    SELECT * INTO prior FROM contribution_ledger_publication WHERE idempotency_key=p_key;
    IF FOUND THEN
        IF ROW(prior.task_id,prior.shop_id,prior.report_hash,prior.checkpoint_id,prior.report_version,
               prior.review_version,prior.review_hash,prior.payload_hash,prior.publication_generation,prior.fence_token)
             IS DISTINCT FROM ROW(p_task,p_shop,p_report,p_checkpoint,p_version,p_review,p_review_hash,p_payload_hash,p_generation,p_fence) THEN
            reason:='IDEMPOTENCY_CONFLICT';
        ELSE
            INSERT INTO contribution_publication_event(publication_id,event_type,idempotency_key,payload_hash,actor_type,source_task_id)
            VALUES(prior.publication_id,'PUBLICATION_REPLAYED',p_key,p_payload_hash,'INTERNAL_SYNTHETIC',p_task);
            RETURN jsonb_build_object('publicationId',prior.publication_id,'taskId',prior.task_id,'shopId',prior.shop_id::text,
                'reportHash',prior.report_hash,'checkpointId',prior.checkpoint_id,'ledgerHash',prior.ledger_hash,
                'payloadHash',prior.payload_hash,'publicationGeneration',prior.publication_generation,'fenceToken',prior.fence_token,
                'createdAt',prior.created_at,'idempotencyKey',prior.idempotency_key);
        END IF;
    ELSIF EXISTS(SELECT 1 FROM contribution_ledger_publication WHERE task_id=p_task AND shop_id=p_shop
                    AND ledger_version='merchant-contribution-ledger.v1') THEN
        reason:='REPORT_ALREADY_PUBLISHED';
    ELSE
        SELECT * INTO current_pointer FROM contribution_current_pointer WHERE shop_id=p_shop;
        IF FOUND AND (p_version<=current_pointer.report_version OR p_generation<=current_pointer.publication_generation
                     OR p_fence<=current_pointer.fence_token) THEN
            reason:='STALE_PUBLICATION';
        END IF;
    END IF;
    IF reason IS NOT NULL THEN
        INSERT INTO contribution_publication_event(event_type,idempotency_key,payload_hash,actor_type,source_task_id)
        VALUES('PUBLICATION_REJECTED',p_key,p_payload_hash,'INTERNAL_SYNTHETIC',p_task);
        RETURN jsonb_build_object('rejected',reason);
    END IF;
    INSERT INTO contribution_ledger_publication(task_id,shop_id,report_hash,checkpoint_id,report_version,review_version,
        review_hash,ledger_version,ledger_hash,source_ledger_report_hash,source_ledger_checkpoint_id,scope,payload_canonical,
        payload_hash,publication_generation,fence_token,idempotency_key)
    VALUES(p_task,p_shop,p_report,p_checkpoint,p_version,p_review,p_review_hash,'merchant-contribution-ledger.v1',
        p_ledger_hash,p_source_hash,p_source_checkpoint,'SYNTHETIC_ONLY',p_payload,p_payload_hash,p_generation,p_fence,p_key)
    RETURNING * INTO prior;
    INSERT INTO contribution_publication_event(publication_id,event_type,idempotency_key,payload_hash,actor_type,source_task_id)
    VALUES (prior.publication_id,'PUBLICATION_CREATED',p_key,p_payload_hash,'INTERNAL_SYNTHETIC',p_task);
    INSERT INTO contribution_current_pointer(shop_id,task_id,publication_id,report_hash,checkpoint_id,report_version,publication_generation,fence_token)
    VALUES(p_shop,p_task,prior.publication_id,p_report,p_checkpoint,p_version,p_generation,p_fence)
    ON CONFLICT(shop_id) DO UPDATE SET task_id=EXCLUDED.task_id,publication_id=EXCLUDED.publication_id,
        report_hash=EXCLUDED.report_hash,checkpoint_id=EXCLUDED.checkpoint_id,report_version=EXCLUDED.report_version,
        publication_generation=EXCLUDED.publication_generation,fence_token=EXCLUDED.fence_token,updated_at=clock_timestamp();
    INSERT INTO contribution_publication_event(publication_id,event_type,idempotency_key,payload_hash,actor_type,source_task_id)
    VALUES (prior.publication_id,'CURRENT_POINTER_ADVANCED',p_key,p_payload_hash,'INTERNAL_SYNTHETIC',p_task);
    RETURN jsonb_build_object('publicationId',prior.publication_id,'taskId',prior.task_id,'shopId',prior.shop_id::text,
        'reportHash',prior.report_hash,'checkpointId',prior.checkpoint_id,'ledgerHash',prior.ledger_hash,
        'payloadHash',prior.payload_hash,'publicationGeneration',prior.publication_generation,'fenceToken',prior.fence_token,
        'createdAt',prior.created_at,'idempotencyKey',prior.idempotency_key);
END $$;

REVOKE ALL ON SCHEMA contribution FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA contribution FROM PUBLIC;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA contribution FROM PUBLIC;
COMMIT;
