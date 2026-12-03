-- Isolated simulation ledger. The runtime role has function access only.
CREATE TABLE ops.marketing_portfolio (
    task_id uuid PRIMARY KEY REFERENCES ops.ops_task_result(task_id),
    portfolio_id uuid UNIQUE NOT NULL,
    source jsonb NOT NULL,
    budget jsonb NOT NULL,
    budget_cents bigint NOT NULL CHECK (budget_cents BETWEEN 0 AND 9007199254740991)
);
CREATE TABLE ops.marketing_proposal (
    proposal_id uuid PRIMARY KEY,
    task_id uuid NOT NULL REFERENCES ops.marketing_portfolio,
    shop_id bigint NOT NULL,
    version integer NOT NULL DEFAULT 1 CHECK (version=1),
    initial_status text NOT NULL CHECK (initial_status IN ('WAITING_SIMULATED_REVIEW','COLLECT_EVIDENCE',
        'DATA_REPAIR','NO_PROPOSAL','NOT_SUPPORTED','REPLAN_REQUIRED')),
    amount_cents bigint NOT NULL CHECK (amount_cents BETWEEN 0 AND 9007199254740991),
    shop_cap_cents bigint NOT NULL CHECK (shop_cap_cents BETWEEN amount_cents AND 9007199254740991),
    content jsonb NOT NULL,
    content_hash bytea NOT NULL CHECK (content_hash=sha256(convert_to(content::text,'UTF8'))),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (task_id,shop_id)
);
CREATE TABLE ops.marketing_event (
    event_id uuid PRIMARY KEY,
    proposal_id uuid NOT NULL REFERENCES ops.marketing_proposal,
    event_type text NOT NULL CHECK(event_type IN ('SIMULATED_APPROVED','SIMULATED_REJECTED','SIMULATED_EXECUTION_RECORDED')),
    category text GENERATED ALWAYS AS
      (CASE WHEN event_type='SIMULATED_EXECUTION_RECORDED' THEN 'EXECUTION' ELSE 'DECISION' END) STORED,
    actor bigint NOT NULL,
    details jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (proposal_id,category)
);
CREATE TABLE ops.marketing_request (
    actor bigint NOT NULL,
    idem uuid NOT NULL,
    body jsonb NOT NULL,
    response jsonb NOT NULL,
    PRIMARY KEY (actor,idem)
);
DO $$
DECLARE tab text;
BEGIN
    FOREACH tab IN ARRAY ARRAY['marketing_portfolio','marketing_proposal','marketing_event','marketing_request'] LOOP
        EXECUTE format('CREATE TRIGGER marketing_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON ops.%I
            FOR EACH STATEMENT EXECUTE FUNCTION ops.reject_mutation()',tab);
        EXECUTE format('REVOKE ALL ON ops.%I FROM PUBLIC,ops_personal_api_runtime',tab);
    END LOOP;
END $$;

CREATE FUNCTION ops.marketing_source(p_task uuid,p_actor bigint,p_shops bigint[],p_managed bigint[]) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
    SELECT jsonb_build_object('taskId',t.task_id,'merchantId',t.task_owner_user_id::text,'runId',t.run_id,
        'generationId',s.generation_id,'fence',s.fence,'checkpointId',s.checkpoint_id,
        'reportHash',encode(s.report_hash,'hex'),'evidenceHash',encode(s.evidence_hash,'hex'),
        'datasetHash',t.input_binding->>'marketingFixtureHash','shops',t.input_binding->'shops')
    FROM ops.ops_task t JOIN ops.ops_merchant_report_staging s USING(task_id)
    JOIN ops.ops_task_result r ON r.task_id=s.task_id AND r.generation_id=s.generation_id
        AND r.fence=s.fence AND r.artifact_hash=s.report_hash
    JOIN ops.ops_admission_gate g ON g.gate_id=1 AND g.mode<>'RESTORE_QUARANTINED' AND NOT g.restore_gap
    WHERE t.task_id=p_task AND t.state='SUCCEEDED' AND t.task_owner_user_id IS NOT NULL
      AND EXISTS (SELECT FROM ops.ops_task_shop sh WHERE sh.task_id=t.task_id)
      AND NOT EXISTS (SELECT FROM ops.ops_task_shop sh WHERE sh.task_id=t.task_id
          AND NOT coalesce(sh.shop_id=ANY(p_shops),false))
      AND (t.task_owner_user_id=p_actor OR NOT EXISTS (SELECT FROM ops.ops_task_shop sh
          WHERE sh.task_id=t.task_id AND NOT coalesce(sh.shop_id=ANY(p_managed),false)))
$$;

CREATE FUNCTION ops.marketing_view(p_task uuid,p_actor bigint,p_shops bigint[],p_managed bigint[],p_owners bigint[]) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
    SELECT jsonb_build_object('status','SIMULATION_ONLY','portfolioId',f.portfolio_id,'source',f.source,
        'portfolioBudgetCents',f.budget_cents,'budget',f.budget,
        'reservedCents',coalesce((SELECT sum(p.amount_cents) FROM ops.marketing_proposal p
            JOIN ops.marketing_event e USING(proposal_id) WHERE p.task_id=f.task_id AND e.event_type='SIMULATED_APPROVED'),0),
        'proposals',coalesce((SELECT jsonb_agg(jsonb_build_object('proposalId',p.proposal_id,'shopId',p.shop_id::text,
            'version',p.version,'amountCents',p.amount_cents,'content',p.content,
            'proposalContentHash',encode(p.content_hash,'hex'),
            'canDecide',f.source->>'merchantId'=p_actor::text AND p.shop_id=ANY(p_owners),
            'status',coalesce((SELECT e.event_type FROM ops.marketing_event e WHERE e.proposal_id=p.proposal_id
                ORDER BY e.category DESC LIMIT 1),p.initial_status),
            'audit',coalesce((SELECT jsonb_agg(jsonb_build_object('eventId',e.event_id,'eventType',e.event_type,
                'actorRole','OWNER','actorUserId',e.actor::text,'createdAt',e.created_at,'details',e.details)
                ORDER BY e.created_at,e.event_id) FROM ops.marketing_event e WHERE e.proposal_id=p.proposal_id),'[]'::jsonb))
            ORDER BY p.shop_id) FROM ops.marketing_proposal p WHERE p.task_id=f.task_id),'[]'::jsonb))
    FROM ops.marketing_portfolio f WHERE f.task_id=p_task AND f.source=ops.marketing_source(p_task,p_actor,p_shops,p_managed)
$$;

CREATE FUNCTION ops.marketing_target(p_proposal uuid,p_actor bigint,p_shops bigint[]) RETURNS jsonb
LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
    SELECT jsonb_build_object('taskId',p.task_id,'shopId',p.shop_id::text,'content',p.content,
        'proposalContentHash',encode(p.content_hash,'hex'),'budget',f.budget,'shops',f.source->'shops')
    FROM ops.marketing_proposal p JOIN ops.marketing_portfolio f USING(task_id)
    WHERE p.proposal_id=p_proposal AND f.source=ops.marketing_source(p.task_id,p_actor,p_shops,ARRAY[]::bigint[])
      AND p.content_hash=sha256(convert_to(p.content::text,'UTF8'))
$$;

-- Acquire potentially contended PG locks before taking short-lived MySQL membership locks.
CREATE FUNCTION ops.marketing_lock(p_actor bigint,p_key uuid,p_proposal uuid,p_shops bigint[]) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
DECLARE target jsonb;
BEGIN
    PERFORM FROM ops.ops_admission_gate WHERE gate_id=1 AND mode<>'RESTORE_QUARANTINED' AND NOT restore_gap FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'MARKETING_NOT_FOUND' USING ERRCODE='02000'; END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended(p_actor::text||'/'||p_key::text,5381));
    target := ops.marketing_target(p_proposal,p_actor,p_shops);
    IF target IS NULL THEN RAISE EXCEPTION 'MARKETING_NOT_FOUND' USING ERRCODE='02000'; END IF;
    PERFORM FROM ops.marketing_portfolio WHERE task_id=(target->>'taskId')::uuid FOR UPDATE;
    RETURN target;
END
$$;

CREATE FUNCTION ops.marketing_write(p_actor bigint,p_key uuid,p_body jsonb,p_shops bigint[],p_owners bigint[],
        p_source jsonb,p_payload jsonb,p_id uuid) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
DECLARE action text := p_body->>'action'; task uuid; row jsonb; prior ops.marketing_request%ROWTYPE;
    budget jsonb; f ops.marketing_portfolio%ROWTYPE; p ops.marketing_proposal%ROWTYPE;
    decision ops.marketing_event%ROWTYPE; used bigint; result jsonb; details jsonb; next_state text;
BEGIN
    PERFORM FROM ops.ops_admission_gate WHERE gate_id=1 AND mode<>'RESTORE_QUARANTINED' AND NOT restore_gap FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION 'MARKETING_NOT_FOUND' USING ERRCODE='02000'; END IF;
    IF action='CREATE' THEN
        task := p_id;
        IF p_source IS NULL OR p_source IS DISTINCT FROM ops.marketing_source(task,p_actor,p_shops,ARRAY[]::bigint[]) THEN
            RAISE EXCEPTION 'MARKETING_NOT_FOUND' USING ERRCODE='02000';
        END IF;
    ELSE
        SELECT * INTO p FROM ops.marketing_proposal WHERE proposal_id=p_id;
        task := p.task_id;
        IF task IS NULL OR ops.marketing_source(task,p_actor,p_shops,ARRAY[]::bigint[]) IS NULL THEN
            RAISE EXCEPTION 'MARKETING_NOT_FOUND' USING ERRCODE='02000';
        END IF;
        IF NOT coalesce(p.shop_id=ANY(p_owners),false) THEN
            RAISE EXCEPTION 'OWNER_REQUIRED' USING ERRCODE='42501';
        END IF;
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended(p_actor::text||'/'||p_key::text,5381));
    SELECT * INTO prior FROM ops.marketing_request WHERE actor=p_actor AND idem=p_key;
    IF FOUND THEN
        IF prior.body IS DISTINCT FROM p_body THEN
            RAISE EXCEPTION 'IDEMPOTENCY_CONFLICT' USING ERRCODE='23505';
        END IF;
        RETURN prior.response;
    END IF;

    IF action='CREATE' THEN
        PERFORM FROM ops.ops_task WHERE task_id=task FOR UPDATE;
        IF NOT EXISTS(SELECT FROM ops.marketing_portfolio WHERE task_id=task) THEN
            budget := p_payload->'budget';
            IF p_source->>'datasetHash' IS NULL OR p_payload->>'status' IS DISTINCT FROM 'SIMULATION_ONLY'
                OR budget->>'allocationPolicyVersion' IS DISTINCT FROM 'portfolio-budget.v1'
                OR jsonb_typeof(p_payload->'proposals') IS DISTINCT FROM 'array'
                OR (SELECT jsonb_agg(r->>'shopId' ORDER BY r->>'shopId')
                      FROM jsonb_array_elements(p_payload->'proposals') r) IS DISTINCT FROM
                   (SELECT jsonb_agg(s ORDER BY s) FROM jsonb_array_elements_text(p_source->'shops') s) THEN
                RAISE EXCEPTION 'MARKETING_SOURCE_INVALID' USING ERRCODE='22023';
            END IF;
            INSERT INTO ops.marketing_portfolio VALUES(task,gen_random_uuid(),p_source,budget,(budget->>'portfolioBudgetCents')::bigint);
            FOR row IN SELECT * FROM jsonb_array_elements(p_payload->'proposals') LOOP
                IF row->>'sourceTaskId' IS DISTINCT FROM task::text
                    OR row->>'sourceReportHash' IS DISTINCT FROM p_source->>'reportHash'
                    OR row->>'datasetHash' IS DISTINCT FROM p_source->>'datasetHash'
                    OR row->>'sourceRunId' IS DISTINCT FROM p_source->>'runId'
                    OR row->>'checkpointId' IS DISTINCT FROM p_source->>'checkpointId'
                    OR row->>'generationId' IS DISTINCT FROM p_source->>'generationId'
                    OR row->>'fence' IS DISTINCT FROM p_source->>'fence'
                    OR row->>'strategyPolicyVersion' IS DISTINCT FROM 'portfolio-strategy.v1'
                    OR row->>'budgetPolicyVersion' IS DISTINCT FROM 'portfolio-budget.v1'
                    OR row->>'scope' IS DISTINCT FROM 'SIMULATION_ONLY' THEN
                    RAISE EXCEPTION 'MARKETING_SOURCE_INVALID' USING ERRCODE='22023';
                END IF;
                INSERT INTO ops.marketing_proposal(proposal_id,task_id,shop_id,initial_status,amount_cents,shop_cap_cents,content,content_hash)
                VALUES(gen_random_uuid(),task,(row->>'shopId')::bigint,
                    CASE WHEN row->>'status'='WAITING_APPROVAL' THEN 'WAITING_SIMULATED_REVIEW' ELSE row->>'status' END,
                    (row#>>'{budget,candidateAllocationCents}')::bigint,(row#>>'{budget,declaredStoreCapCents}')::bigint,
                    row,sha256(convert_to(row::text,'UTF8')));
            END LOOP;
        END IF;
    ELSE
        SELECT * INTO STRICT f FROM ops.marketing_portfolio WHERE task_id=task FOR UPDATE;
        IF p.version IS DISTINCT FROM (p_body->>'version')::int
            OR p.content_hash IS DISTINCT FROM sha256(convert_to(p.content::text,'UTF8'))
            OR p_payload->>'proposalContentHash' IS DISTINCT FROM encode(p.content_hash,'hex')
            OR p.initial_status<>'WAITING_SIMULATED_REVIEW' THEN
            RAISE EXCEPTION 'PROPOSAL_VERSION_OR_STATE_CONFLICT' USING ERRCODE='P5301';
        END IF;
        SELECT * INTO decision FROM ops.marketing_event WHERE proposal_id=p_id AND category='DECISION';
        SELECT coalesce(sum(z.amount_cents),0) INTO used FROM ops.marketing_proposal z
            JOIN ops.marketing_event e USING(proposal_id) WHERE z.task_id=task AND e.event_type='SIMULATED_APPROVED';
        details := jsonb_build_object('proposalId',p_id,'proposalVersion',p.version,'scope','SIMULATION_ONLY',
            'realMarketingWrites',false,'validation',p_payload->'validation','source',f.source,
            'budgetSnapshotHash',encode(sha256(convert_to(f.budget::text,'UTF8')),'hex'),
            'proposalContentHash',encode(p.content_hash,'hex'));
        IF action='DECIDE' THEN
            IF decision.event_id IS NOT NULL THEN
                RAISE EXCEPTION 'DECISION_ALREADY_RECORDED' USING ERRCODE='P5301';
            END IF;
            IF p_body->'acknowledged' IS DISTINCT FROM 'true'::jsonb THEN
                RAISE EXCEPTION 'SIMULATION_ACKNOWLEDGEMENT_REQUIRED' USING ERRCODE='22023';
            END IF;
            details := details||jsonb_build_object('acknowledged',true);
            IF p_body->>'decision'='APPROVE' AND p_payload#>>'{validation,javaDecisionValidationStatus}'='PASS' THEN
                IF p.amount_cents<=0 OR used>f.budget_cents-p.amount_cents THEN
                    RAISE EXCEPTION 'SIMULATED_BUDGET_INSUFFICIENT' USING ERRCODE='P5302';
                END IF;
                next_state := 'SIMULATED_APPROVED';
                details := details||jsonb_build_object('reservationId',gen_random_uuid(),'reservedCents',p.amount_cents,
                    'budgetSnapshotHash',encode(sha256(convert_to(f.budget::text,'UTF8')),'hex'),
                    'portfolioReservedCents',used+p.amount_cents);
            ELSIF p_body->>'decision'='REJECT' AND length(btrim(p_body->>'reason')) BETWEEN 1 AND 400 THEN
                next_state := 'SIMULATED_REJECTED';
                details := details||jsonb_build_object('reason',p_body->>'reason');
            END IF;
        ELSIF action='SIMULATE' THEN
            IF decision.event_type IS DISTINCT FROM 'SIMULATED_APPROVED' OR used>f.budget_cents
                OR decision.details->>'budgetSnapshotHash' IS DISTINCT FROM encode(sha256(convert_to(f.budget::text,'UTF8')),'hex')
                OR EXISTS(SELECT FROM ops.marketing_event WHERE proposal_id=p_id AND category='EXECUTION') THEN
                RAISE EXCEPTION 'SIMULATION_STATE_CONFLICT' USING ERRCODE='P5301';
            END IF;
            IF p_payload#>>'{validation,javaDecisionValidationStatus}'='PASS' THEN
                next_state := 'SIMULATED_EXECUTION_RECORDED';
                details := details||jsonb_build_object('approvalDecisionId',decision.event_id,
                    'budgetSnapshotHash',decision.details->>'budgetSnapshotHash');
                details := details||jsonb_build_object('executionResultHash',encode(sha256(convert_to(details::text,'UTF8')),'hex'));
            END IF;
        END IF;
        IF next_state IS NULL THEN RAISE EXCEPTION 'MARKETING_ACTION_INVALID' USING ERRCODE='22023'; END IF;
        INSERT INTO ops.marketing_event(event_id,proposal_id,actor,event_type,details)
            VALUES(gen_random_uuid(),p_id,p_actor,next_state,details);
    END IF;

    -- Permissions are projected live by the API after replay. Never persist authority in a receipt.
    result := ops.marketing_view(task,p_actor,p_shops,ARRAY[]::bigint[],ARRAY[]::bigint[]);
    INSERT INTO ops.marketing_request VALUES(p_actor,p_key,p_body,result);
    RETURN result;
END
$$;

REVOKE EXECUTE ON FUNCTION ops.marketing_source(uuid,bigint,bigint[],bigint[]),ops.marketing_view(uuid,bigint,bigint[],bigint[],bigint[]),
    ops.marketing_target(uuid,bigint,bigint[]),ops.marketing_lock(bigint,uuid,uuid,bigint[]),
    ops.marketing_write(bigint,uuid,jsonb,bigint[],bigint[],jsonb,jsonb,uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops.marketing_source(uuid,bigint,bigint[],bigint[]),ops.marketing_view(uuid,bigint,bigint[],bigint[],bigint[]),
    ops.marketing_target(uuid,bigint,bigint[]),ops.marketing_lock(bigint,uuid,uuid,bigint[]),
    ops.marketing_write(bigint,uuid,jsonb,bigint[],bigint[],jsonb,jsonb,uuid)
    TO ops_personal_api_runtime;
