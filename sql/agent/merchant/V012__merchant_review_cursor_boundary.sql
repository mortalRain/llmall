-- V011 history semantics and grants are retained. A sequence is a scoped cursor.
CREATE OR REPLACE FUNCTION ops.merchant_review_view(p_task uuid,p_shop bigint,p_actor bigint,p_shops bigint[],p_managed bigint[],p_before bigint)
RETURNS jsonb LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,ops,pg_temp AS $$
    WITH source AS (
        SELECT ops.marketing_source(p_task,p_actor,p_shops,p_managed) AS receipt
        WHERE p_shop=ANY(p_shops) AND EXISTS (
            SELECT FROM ops.ops_task_shop sh WHERE sh.task_id=p_task AND sh.shop_id=p_shop)
    ), page AS (
        SELECT v.seq,ops.merchant_review_json(v) AS entry
        FROM ops.merchant_review_record v JOIN source ON source.receipt IS NOT NULL
        WHERE v.task_id=p_task AND v.shop_id=p_shop AND (p_before IS NULL OR v.seq<p_before)
        ORDER BY v.seq DESC LIMIT 51
    )
    SELECT CASE WHEN p_before IS NOT NULL AND NOT EXISTS (
        SELECT FROM ops.merchant_review_record v WHERE v.seq=p_before AND v.task_id=p_task AND v.shop_id=p_shop
    ) THEN jsonb_build_object('cursorRejected',true)
    ELSE jsonb_build_object('source',source.receipt,'history',coalesce((
        SELECT jsonb_agg(entry ORDER BY seq DESC) FROM (SELECT * FROM page ORDER BY seq DESC LIMIT 50) visible
    ),'[]'::jsonb),'current',coalesce((
        SELECT jsonb_agg(entry) FROM (
            SELECT DISTINCT ON (v.anchor->>'signalCode') ops.merchant_review_json(v) AS entry
            FROM ops.merchant_review_record v WHERE v.task_id=p_task AND v.shop_id=p_shop
            ORDER BY v.anchor->>'signalCode',v.review_version DESC
        ) latest
    ),'[]'::jsonb),'nextCursor',CASE WHEN (SELECT count(*) FROM page)>50
        THEN (SELECT page.seq::text FROM page ORDER BY page.seq DESC LIMIT 1 OFFSET 49) END)
    END FROM source WHERE source.receipt IS NOT NULL
$$;
