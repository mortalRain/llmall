-- Synthetic test database only. Ordinary admission keeps the existing 1–3 shop contract.
ALTER TABLE ops.ops_task_shop DROP CONSTRAINT ops_task_shop_ordinal_check;
ALTER TABLE ops.ops_task_shop ADD CHECK (ordinal BETWEEN 1 AND 6);

CREATE FUNCTION ops.wp15_finance_scope(binding jsonb) RETURNS boolean
LANGUAGE sql IMMUTABLE STRICT SET search_path=pg_catalog AS $$
    SELECT coalesce(binding->>'financialEvidenceContract'='wp15-financial-bundle.v1'
        AND binding->>'financialEvidenceBundleHash' ~ '^[0-9a-f]{64}$'
        AND binding->>'marketingFixtureHash' ~ '^[0-9a-f]{64}$'
        AND binding->'shops'='["707","708","709","717","718","719"]'::jsonb,false)
$$;

CREATE OR REPLACE FUNCTION ops.check_three_shops() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
DECLARE
    enrolled ops.ops_task%ROWTYPE;
    shops numeric[];
BEGIN
    SELECT * INTO STRICT enrolled FROM ops.ops_task WHERE task_id=NEW.task_id;
    SELECT array_agg(shop_id ORDER BY ordinal) INTO shops FROM ops.ops_task_shop WHERE task_id=NEW.task_id;
    IF enrolled.task_owner_user_id=7001 AND ops.wp15_finance_scope(enrolled.input_binding) THEN
        IF shops IS DISTINCT FROM ARRAY[707,708,709,717,718,719]::numeric[] THEN
            RAISE EXCEPTION 'WP15_FINANCIAL_SHOP_SCOPE' USING ERRCODE='23514';
        END IF;
    ELSIF enrolled.task_owner_user_id IS NOT NULL THEN
        IF cardinality(shops) NOT BETWEEN 1 AND 3 THEN
            RAISE EXCEPTION 'MERCHANT_SHOP_COUNT_INVALID' USING ERRCODE='23514';
        END IF;
    ELSIF cardinality(shops) IS DISTINCT FROM 3 THEN
        RAISE EXCEPTION 'THREE_SHOPS_REQUIRED' USING ERRCODE='23514';
    END IF;
    RETURN NULL;
END $$;

CREATE FUNCTION ops.wp15_admit(p_user bigint,p_task uuid,p_run uuid,p_key uuid,p_operating text,p_bundle text)
RETURNS uuid LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
DECLARE
    account uuid;
    stamp timestamptz;
    binding jsonb;
    wire bytea;
    prior ops.ops_task%ROWTYPE;
BEGIN
    IF p_user IS DISTINCT FROM 7001 OR p_task IS NULL OR p_run IS NULL
        OR p_key IS NULL OR substring(p_key::text,15,1) <> '7'
        OR substring(p_key::text,20,1) NOT IN ('8','9','a','b') THEN
        RAISE EXCEPTION 'WP15_SYNTHETIC_ADMISSION_SCOPE' USING ERRCODE='23514';
    END IF;
    PERFORM gate_id FROM ops.ops_admission_gate
        WHERE gate_id=1 AND mode<>'RESTORE_QUARANTINED' AND NOT restore_gap FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION 'ADMISSION_QUARANTINED' USING ERRCODE='55000'; END IF;
    stamp := clock_timestamp();
    IF to_timestamp((('x' || left(replace(p_key::text, '-', ''), 12))::bit(48)::bigint) / 1000.0)
       NOT BETWEEN stamp-interval '24 hours' AND stamp+interval '60 seconds' THEN
        RAISE EXCEPTION 'IDEMPOTENCY_KEY_EXPIRED' USING ERRCODE='23514';
    END IF;
    account := ops.merchant_compat_user(p_user);
    binding := jsonb_build_object('stock','READ_ONLY','start','2026-11-20','end','2026-11-27',
        'shops','["707","708","709","717","718","719"]'::jsonb,'marketingFixtureHash',p_operating,
        'financialEvidenceContract','wp15-financial-bundle.v1','financialEvidenceBundleHash',p_bundle);
    IF NOT ops.wp15_finance_scope(binding) THEN
        RAISE EXCEPTION 'WP15_FINANCIAL_BUNDLE_INVALID' USING ERRCODE='23514';
    END IF;
    -- jcs-json in the frozen worker expects sorted keys and compact JSON. Here all keys and values are ASCII.
    wire := convert_to(format('{"end":"2026-11-27","financialEvidenceBundleHash":"%s","financialEvidenceContract":"wp15-financial-bundle.v1","marketingFixtureHash":"%s","shops":["707","708","709","717","718","719"],"start":"2026-11-20","stock":"READ_ONLY"}',
                              p_bundle,p_operating),'UTF8');
    SELECT * INTO prior FROM ops.ops_task WHERE kind='PORTFOLIO_ANALYSIS' AND idem_key=p_key AND owner_id=account
        AND workspace_id='00000000-0000-0000-0000-000000000038';
    IF FOUND THEN
        IF (prior.task_id,prior.run_id,prior.request_bytes) IS DISTINCT FROM (p_task,p_run,wire) THEN
            RAISE EXCEPTION 'IDEMPOTENCY_CONFLICT' USING ERRCODE='23505';
        END IF;
        RETURN prior.task_id;
    END IF;
    INSERT INTO ops.ops_task(task_id,run_id,workspace_id,owner_id,created_by,kind,idem_key,request_hash,request_bytes,
        authorization_snapshot_hash,input_binding_hash,input_binding,state,version,created_at,queued_at,status_updated_at,
        updated_at,deadline_at,actor_user_id,task_owner_user_id)
    VALUES(p_task,p_run,'00000000-0000-0000-0000-000000000038',account,account,'PORTFOLIO_ANALYSIS',p_key,
        sha256(wire),wire,sha256(convert_to(account::text,'UTF8')),sha256(wire),binding,
        'QUEUED',2,stamp,stamp,stamp,stamp,stamp+interval '2 minutes',p_user,p_user);
    INSERT INTO ops.ops_task_shop(task_id,shop_id,ordinal)
    SELECT p_task,id,ordinal FROM unnest(ARRAY[707,708,709,717,718,719]) WITH ORDINALITY AS selected(id,ordinal);
    PERFORM ops.append_event(p_task,NULL,'ACCEPTED','USER',account,'ACCEPTED',NULL,NULL,NULL);
    PERFORM ops.append_event(p_task,'ACCEPTED','QUEUED','SPRING',NULL,'QUEUED',NULL,NULL,NULL);
    RETURN p_task;
END $$;

CREATE FUNCTION ops.wp15_report_bundle(p_run uuid) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
    SELECT jsonb_build_object('taskId',t.task_id,'runId',t.run_id,'generationId',g.generation_id,'fence',g.fence,
        'datasetHash',t.input_binding->>'marketingFixtureHash','financialEvidenceContract',t.input_binding->>'financialEvidenceContract',
        'financialEvidenceBundleHash',t.input_binding->>'financialEvidenceBundleHash','shopIds',t.input_binding->'shops')
    FROM ops.ops_task t
    JOIN ops.ops_attempt a ON a.task_id=t.task_id
    JOIN ops.ops_attempt_generation g ON g.attempt_id=a.attempt_id
    WHERE t.run_id=p_run AND t.state='RUNNING' AND t.task_owner_user_id=7001
        AND g.generation_status='ACTIVE' AND ops.wp15_finance_scope(t.input_binding)
$$;

REVOKE ALL ON FUNCTION ops.wp15_finance_scope(jsonb),ops.wp15_admit(bigint,uuid,uuid,uuid,text,text),
    ops.wp15_report_bundle(uuid) FROM PUBLIC;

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
       AND ((SELECT count(*) FROM ops.ops_task_shop AS q WHERE q.task_id=t.task_id)
              BETWEEN (CASE WHEN t.task_owner_user_id IS NOT NULL THEN 1 ELSE 3 END) AND 3
            OR (t.task_owner_user_id=7001 AND ops.wp15_finance_scope(t.input_binding)
                 AND (SELECT count(*) FROM ops.ops_task_shop AS q WHERE q.task_id=t.task_id)=6))
       AND NOT EXISTS (SELECT FROM ops.ops_task_shop AS q WHERE q.task_id = t.task_id
                        AND NOT (q.shop_id = ANY(s.shops)))
     ORDER BY t.created_at DESC, t.task_id DESC
     LIMIT greatest(1, least(100, coalesce(p_limit, 20)));
$$;
