-- Install only in the isolated operational report database.
CREATE FUNCTION ops.notify_synthetic_report_published() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,ops AS $$
BEGIN
    IF EXISTS(SELECT 1 FROM ops_task WHERE task_id=NEW.task_id
                     AND input_binding->>'marketingFixtureHash' ~ '^[0-9a-f]{64}$') THEN
        PERFORM pg_notify('wp14_synthetic_report_published',NEW.task_id::text);
    END IF;
    RETURN NEW;
END $$;
REVOKE ALL ON FUNCTION ops.notify_synthetic_report_published() FROM PUBLIC;
CREATE TRIGGER wp14_report_published AFTER INSERT ON ops.ops_task_result
FOR EACH ROW EXECUTE FUNCTION ops.notify_synthetic_report_published();
