-- Append-only review records. Runtime receives function access only.
CREATE TABLE ops.merchant_review_record (
    seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    review_id uuid NOT NULL UNIQUE,
    task_id uuid NOT NULL REFERENCES ops.ops_task_result(task_id),
    shop_id bigint NOT NULL,
    reviewer_id bigint NOT NULL,
    idem uuid NOT NULL,
    command jsonb NOT NULL,
    anchor jsonb NOT NULL,
    review_version integer NOT NULL CHECK (review_version > 0),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (reviewer_id, idem)
);

CREATE UNIQUE INDEX merchant_review_version ON ops.merchant_review_record
    (task_id,shop_id,(anchor->>'signalCode'),review_version);
CREATE INDEX merchant_review_history ON ops.merchant_review_record (task_id,shop_id,seq DESC);
CREATE TRIGGER merchant_review_immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON ops.merchant_review_record
    FOR EACH STATEMENT EXECUTE FUNCTION ops.reject_mutation();
REVOKE ALL ON ops.merchant_review_record FROM PUBLIC,ops_personal_api_runtime;

CREATE FUNCTION ops.merchant_review_source(p_task uuid,p_shop bigint,p_actor bigint,p_shops bigint[],p_managed bigint[])
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
    SELECT src.receipt || jsonb_build_object('artifact',convert_from(s.report,'UTF8'))
    FROM ops.ops_merchant_report_staging s CROSS JOIN LATERAL (
        SELECT ops.marketing_source(p_task,p_actor,p_shops,p_managed) AS receipt
    ) src
    WHERE s.task_id=p_task AND src.receipt IS NOT NULL
      AND p_shop=ANY(p_shops) AND EXISTS (
        SELECT FROM ops.ops_task_shop sh WHERE sh.task_id=p_task AND sh.shop_id=p_shop)
$$;

CREATE FUNCTION ops.merchant_review_json(v ops.merchant_review_record) RETURNS jsonb
LANGUAGE sql STABLE SET search_path=pg_catalog,ops,pg_temp AS $$
    SELECT v.anchor || jsonb_build_object(
        'contractVersion','merchant-review-record.v1','reviewId',v.review_id,'taskId',v.task_id,'shopId',v.shop_id::text,
        'reviewerId',v.reviewer_id::text,'reviewAction',v.command->>'reviewAction','reviewComment',v.command->>'reviewComment',
        'createdAt',v.created_at,'updatedAt',v.created_at,'idempotencyKey',v.idem,'reviewVersion',v.review_version,
        'result','RECORDED')
$$;

CREATE FUNCTION ops.merchant_review_view(p_task uuid,p_shop bigint,p_actor bigint,p_shops bigint[],p_managed bigint[],p_before bigint)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
    SELECT jsonb_build_object('source',src.receipt,'history',coalesce((
        SELECT jsonb_agg(ops.merchant_review_json(page) ORDER BY page.seq DESC) FROM (
            SELECT v.* FROM ops.merchant_review_record v
            WHERE v.task_id=p_task AND v.shop_id=p_shop AND (p_before IS NULL OR v.seq<p_before)
            ORDER BY v.seq DESC LIMIT 50
        ) page),'[]'::jsonb),'current',coalesce((
        SELECT jsonb_agg(ops.merchant_review_json(latest)) FROM (
            SELECT DISTINCT ON (v.anchor->>'signalCode') v.* FROM ops.merchant_review_record v
            WHERE v.task_id=p_task AND v.shop_id=p_shop
            ORDER BY v.anchor->>'signalCode',v.review_version DESC
        ) latest),'[]'::jsonb),'nextCursor',(
        SELECT w.seq::text FROM ops.merchant_review_record w
        WHERE w.task_id=p_task AND w.shop_id=p_shop AND (p_before IS NULL OR w.seq<p_before)
        ORDER BY w.seq DESC LIMIT 1 OFFSET 49
    ))
    FROM (SELECT ops.marketing_source(p_task,p_actor,p_shops,p_managed) AS receipt) src
    WHERE src.receipt IS NOT NULL AND p_shop=ANY(p_shops) AND EXISTS (
        SELECT FROM ops.ops_task_shop sh WHERE sh.task_id=p_task AND sh.shop_id=p_shop)
$$;

CREATE FUNCTION ops.merchant_review_write(p_task uuid,p_shop bigint,p_actor bigint,p_shops bigint[],p_managed bigint[],
     p_owners bigint[],p_idem uuid,p_id uuid,p_command jsonb,p_anchor jsonb)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
DECLARE src jsonb; prior ops.merchant_review_record; next_version integer;
BEGIN
    src := ops.marketing_source(p_task,p_actor,p_shops,p_managed);
    IF src IS NULL OR NOT coalesce(p_shop=ANY(p_shops),false) OR NOT EXISTS (SELECT FROM ops.ops_task_shop sh WHERE sh.task_id=p_task AND sh.shop_id=p_shop) THEN
        RAISE EXCEPTION 'REVIEW_NOT_FOUND' USING ERRCODE='02000';
    END IF;
    IF NOT coalesce(p_shop=ANY(p_owners),false) THEN
        RAISE EXCEPTION 'OWNER_REQUIRED' USING ERRCODE='42501';
    END IF;
    IF src->>'datasetHash' IS NULL OR src->>'reportHash' IS DISTINCT FROM p_anchor->>'reportHash'
       OR src->>'checkpointId' IS DISTINCT FROM p_anchor->>'checkpointId'
       OR p_anchor->>'signalContractVersion' IS DISTINCT FROM 'business-signal-contract.v1'
       OR NOT coalesce(p_anchor->>'signalHash' ~ '^[a-f0-9]{64}$', false)
       OR NOT coalesce(p_anchor->>'signalCode' ~ '^[A-Z_]{1,80}$', false)
       OR p_command->>'signalCode' IS DISTINCT FROM p_anchor->>'signalCode'
       OR p_command->>'signalHash' IS DISTINCT FROM p_anchor->>'signalHash'
       OR p_command->>'reportHash' IS DISTINCT FROM p_anchor->>'reportHash'
       OR NOT coalesce(jsonb_typeof(p_anchor->'evidenceRefs')='array',false)
       OR NOT coalesce(p_command->>'reviewAction' IN ('CONFIRM_ISSUE','DISPUTE_FINDING','REQUEST_EVIDENCE','DEFER_REVIEW'),false)
       OR length(coalesce(p_command->>'reviewComment',''))>800 THEN
        RAISE EXCEPTION 'REVIEW_BINDING_INVALID' USING ERRCODE='22023';
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('review-idem/' || p_actor || '/' || p_idem,411));
    SELECT * INTO prior FROM ops.merchant_review_record WHERE reviewer_id=p_actor AND idem=p_idem;
    IF FOUND THEN
        IF prior.task_id<>p_task OR prior.shop_id<>p_shop OR prior.command IS DISTINCT FROM p_command
           OR prior.anchor IS DISTINCT FROM p_anchor THEN
            RAISE EXCEPTION 'REVIEW_IDEMPOTENCY_CONFLICT' USING ERRCODE='23505';
        END IF;
        RETURN ops.merchant_review_json(prior);
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('review-signal/' || p_task || '/' || p_shop || '/' || (p_anchor->>'signalCode'),412));
    SELECT coalesce(max(v.review_version),0)+1 INTO next_version
        FROM ops.merchant_review_record v WHERE v.task_id=p_task AND v.shop_id=p_shop AND v.anchor->>'signalCode'=p_anchor->>'signalCode';
    INSERT INTO ops.merchant_review_record(review_id,task_id,shop_id,reviewer_id,idem,command,anchor,review_version)
        VALUES(p_id,p_task,p_shop,p_actor,p_idem,p_command,p_anchor,next_version) RETURNING * INTO prior;
    RETURN ops.merchant_review_json(prior);
END $$;

REVOKE ALL ON FUNCTION ops.merchant_review_json(ops.merchant_review_record),
    ops.merchant_review_source(uuid,bigint,bigint,bigint[],bigint[]),
    ops.merchant_review_view(uuid,bigint,bigint,bigint[],bigint[],bigint),
    ops.merchant_review_write(uuid,bigint,bigint,bigint[],bigint[],bigint[],uuid,uuid,jsonb,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops.merchant_review_source(uuid,bigint,bigint,bigint[],bigint[]),
    ops.merchant_review_view(uuid,bigint,bigint,bigint[],bigint[],bigint),
    ops.merchant_review_write(uuid,bigint,bigint,bigint[],bigint[],bigint[],uuid,uuid,jsonb,jsonb) TO ops_personal_api_runtime;
