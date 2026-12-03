-- Isolated admission only. V015 remains the authority for the fixed six-store shape.
CREATE TABLE ops.wp16_financial_registration (
    task_id uuid PRIMARY KEY,
    run_id uuid NOT NULL UNIQUE,
    operating_hash text NOT NULL CHECK (operating_hash ~ '^[0-9a-f]{64}$'),
    bundle_hash text NOT NULL CHECK (bundle_hash ~ '^[0-9a-f]{64}$'),
    sources jsonb NOT NULL CHECK (jsonb_typeof(sources)='array'),
    registered_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
REVOKE ALL ON ops.wp16_financial_registration FROM PUBLIC;
CREATE TRIGGER wp16_registration_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON ops.wp16_financial_registration
FOR EACH STATEMENT EXECUTE FUNCTION ops.reject_mutation();

CREATE FUNCTION ops.wp16_register_financial_bundle(p_task uuid,p_run uuid,p_operating text,p_sources jsonb)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
DECLARE
    ordered_sources jsonb;
    canonical_sources text;
    bundle text;
    registered ops.wp16_financial_registration%ROWTYPE;
BEGIN
    IF p_task IS NULL OR p_run IS NULL OR p_operating IS NULL OR p_operating !~ '^[0-9a-f]{64}$'
       OR jsonb_typeof(p_sources) IS DISTINCT FROM 'array' THEN
        RAISE EXCEPTION 'WP16_FINANCIAL_REGISTRATION_INVALID' USING ERRCODE='23514';
    END IF;
    IF jsonb_array_length(p_sources)<>6 OR EXISTS (
        SELECT FROM jsonb_array_elements(p_sources) WITH ORDINALITY AS entries(source,position)
        WHERE jsonb_typeof(source) IS DISTINCT FROM 'object'
           OR source->>'shopId' IS DISTINCT FROM
                (ARRAY['707','708','709','717','718','719']::text[])[entries.position::int]
           OR source->>'taskId' IS DISTINCT FROM p_task::text
           OR source->>'runId' IS DISTINCT FROM p_run::text
           OR source->>'scope' IS DISTINCT FROM 'SYNTHETIC_ONLY'
           OR source->>'datasetId' IS DISTINCT FROM format('wp14:%s:%s:%s',p_task,p_run,source->>'shopId')
           OR source->>'operatingDatasetHash' IS DISTINCT FROM p_operating
           OR EXISTS (
               SELECT FROM unnest(ARRAY['shopId','datasetHash','lineAllocationHash','originalWp7DatasetHash']) f(key)
               WHERE jsonb_typeof(source->key) IS DISTINCT FROM 'string'
                  OR (key<>'shopId' AND source->>key !~ '^[0-9a-f]{64}$')
           )
    ) OR (
        SELECT count(DISTINCT source->>'datasetHash') FROM jsonb_array_elements(p_sources) source
    )<>6 THEN
        RAISE EXCEPTION 'WP16_FINANCIAL_SOURCE_INVALID' USING ERRCODE='23514';
    END IF;

    -- Match the frozen WP15 canonical JSON framing. All interpolated values are
    -- validated ASCII digits, hex digests, or canonical UUIDs.
    SELECT jsonb_agg(jsonb_build_object('shopId',source->>'shopId','datasetHash',source->>'datasetHash',
                                      'lineAllocationHash',source->>'lineAllocationHash',
                                      'originalWp7DatasetHash',source->>'originalWp7DatasetHash') ORDER BY position),
           string_agg(format('{"datasetHash":"%s","lineAllocationHash":"%s","originalWp7DatasetHash":"%s","shopId":"%s"}',
                                    source->>'datasetHash',source->>'lineAllocationHash',
                                    source->>'originalWp7DatasetHash',source->>'shopId'),',' ORDER BY position)
    INTO ordered_sources,canonical_sources
    FROM jsonb_array_elements(p_sources) WITH ORDINALITY AS entries(source,position);
    bundle := encode(sha256(convert_to(format(
        '{"contractVersion":"wp15-financial-bundle.v1","datasetHash":"%s","runId":"%s","sources":[%s],"taskId":"%s"}',
        p_operating,p_run,canonical_sources,p_task),'UTF8')),'hex');

    INSERT INTO ops.wp16_financial_registration(task_id,run_id,operating_hash,bundle_hash,sources)
    VALUES(p_task,p_run,p_operating,bundle,ordered_sources) ON CONFLICT DO NOTHING;
    SELECT * INTO registered FROM ops.wp16_financial_registration WHERE task_id=p_task;
    IF NOT FOUND OR (registered.run_id,registered.operating_hash,registered.bundle_hash,registered.sources)
                    IS DISTINCT FROM (p_run,p_operating,bundle,ordered_sources) THEN
        RAISE EXCEPTION 'WP16_FINANCIAL_REGISTRATION_CONFLICT' USING ERRCODE='23505';
    END IF;
    RETURN bundle;
END $$;
REVOKE ALL ON FUNCTION ops.wp16_register_financial_bundle(uuid,uuid,text,jsonb) FROM PUBLIC;

CREATE FUNCTION ops.wp16_require_financial_registration(p_task uuid,p_run uuid,p_operating text,p_bundle text)
RETURNS void LANGUAGE plpgsql STABLE SET search_path=pg_catalog,ops,pg_temp AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM ops.wp16_financial_registration
                   WHERE task_id=p_task AND run_id=p_run AND operating_hash=p_operating AND bundle_hash=p_bundle) THEN
        RAISE EXCEPTION 'WP16_FINANCIAL_BUNDLE_UNREGISTERED' USING ERRCODE='23514';
    END IF;
END $$;
REVOKE ALL ON FUNCTION ops.wp16_require_financial_registration(uuid,uuid,text,text) FROM PUBLIC;

-- Preserve the V015 function body. Guard replays before V015 can return a prior
-- admission. Only the same isolated intake account can call the guarded entry.
ALTER FUNCTION ops.wp15_admit(bigint,uuid,uuid,uuid,text,text) RENAME TO wp15_admit_v015_internal;
REVOKE ALL ON FUNCTION ops.wp15_admit_v015_internal(bigint,uuid,uuid,uuid,text,text) FROM PUBLIC;

CREATE FUNCTION ops.wp15_admit(p_user bigint,p_task uuid,p_run uuid,p_key uuid,p_operating text,p_bundle text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
BEGIN
    IF p_user=7001 AND p_task IS NOT NULL AND p_run IS NOT NULL
       AND p_operating ~ '^[0-9a-f]{64}$' AND p_bundle ~ '^[0-9a-f]{64}$' THEN
        PERFORM ops.wp16_require_financial_registration(p_task,p_run,p_operating,p_bundle);
    END IF;
    RETURN ops.wp15_admit_v015_internal(p_user,p_task,p_run,p_key,p_operating,p_bundle);
END $$;
REVOKE ALL ON FUNCTION ops.wp15_admit(bigint,uuid,uuid,uuid,text,text) FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='wp15_intake') THEN
        REVOKE ALL ON FUNCTION ops.wp15_admit_v015_internal(bigint,uuid,uuid,uuid,text,text) FROM wp15_intake;
        GRANT EXECUTE ON FUNCTION ops.wp15_admit(bigint,uuid,uuid,uuid,text,text) TO wp15_intake;
    END IF;
END $$;

CREATE FUNCTION ops.wp16_guard_financial_task() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
BEGIN
    IF TG_OP='UPDATE' AND (
        OLD.input_binding ?| ARRAY['financialEvidenceContract','financialEvidenceBundleHash']
        OR NEW.input_binding ?| ARRAY['financialEvidenceContract','financialEvidenceBundleHash']
    ) THEN
        IF ROW(NEW.task_id,NEW.run_id,NEW.input_binding,NEW.task_owner_user_id,NEW.actor_user_id)
           IS DISTINCT FROM ROW(OLD.task_id,OLD.run_id,OLD.input_binding,OLD.task_owner_user_id,OLD.actor_user_id) THEN
            RAISE EXCEPTION 'WP16_FINANCIAL_TASK_IMMUTABLE' USING ERRCODE='55000';
        END IF;
    ELSIF TG_OP='INSERT' AND NEW.input_binding ?| ARRAY['financialEvidenceContract','financialEvidenceBundleHash'] THEN
        IF NEW.task_owner_user_id IS DISTINCT FROM 7001 OR NOT ops.wp15_finance_scope(NEW.input_binding) THEN
            RAISE EXCEPTION 'WP16_FINANCIAL_TASK_SCOPE' USING ERRCODE='23514';
        END IF;
        PERFORM ops.wp16_require_financial_registration(NEW.task_id,NEW.run_id,
            NEW.input_binding->>'marketingFixtureHash',NEW.input_binding->>'financialEvidenceBundleHash');
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION ops.wp16_guard_financial_task() FROM PUBLIC;
CREATE TRIGGER wp16_require_registered_financial_task
BEFORE INSERT OR UPDATE OF task_id,run_id,input_binding,task_owner_user_id,actor_user_id ON ops.ops_task
FOR EACH ROW EXECUTE FUNCTION ops.wp16_guard_financial_task();
