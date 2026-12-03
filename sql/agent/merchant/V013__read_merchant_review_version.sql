-- Read an immutable review by exact scoped version. No new ledger write grant.
CREATE FUNCTION ops.merchant_review_version(p_task uuid,p_shop bigint,p_actor bigint,p_shops bigint[],p_managed bigint[],
        p_signal text,p_version integer)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
    SELECT jsonb_build_object('source',src.receipt,'current',jsonb_build_array(ops.merchant_review_json(v)))
    FROM ops.merchant_review_record v
    CROSS JOIN LATERAL (SELECT ops.marketing_source(p_task,p_actor,p_shops,p_managed) AS receipt) src
    WHERE src.receipt IS NOT NULL AND p_shop=ANY(p_shops) AND v.task_id=p_task AND v.shop_id=p_shop
      AND v.anchor->>'signalCode'=p_signal AND v.review_version=p_version
$$;
REVOKE ALL ON FUNCTION ops.merchant_review_version(uuid,bigint,bigint,bigint[],bigint[],text,integer) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops.merchant_review_version(uuid,bigint,bigint,bigint[],bigint[],text,integer)
    TO ops_personal_api_runtime;
