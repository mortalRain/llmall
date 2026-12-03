-- Expose only the expired, consumed Docker generation in the singleton slot to Recovery.
-- OPEN permits, staged results, restore quarantine and all other generations are excluded.
CREATE FUNCTION ops.read_expired_docker_worker(p_control_epoch uuid)
RETURNS TABLE(task_id uuid, generation_id uuid, generation_epoch uuid, fence bigint, task_version bigint,
              process_identity varchar)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, ops, pg_temp AS $$
    SELECT t.task_id, g.generation_id, g.dispatch_epoch, g.fence, t.version, g.process_identity
    FROM ops.ops_admission_gate gate
    JOIN ops.ops_dispatch_slot slot ON slot.slot_id = 1
    JOIN ops.ops_attempt_generation g ON g.generation_id = slot.current_generation_id
    JOIN ops.ops_attempt a ON a.attempt_id = g.attempt_id AND a.attempt_id = slot.current_attempt_id
    JOIN ops.ops_task t ON t.task_id = a.task_id
    WHERE gate.gate_id = 1 AND gate.mode = 'NORMAL' AND NOT gate.restore_gap
      AND gate.dispatch_epoch = p_control_epoch AND g.dispatch_epoch = p_control_epoch
      AND t.task_owner_user_id IS NOT NULL AND t.state IN ('RUNNING', 'CANCEL_REQUESTED', 'UNKNOWN')
      AND g.generation_status = 'ACTIVE' AND g.permit_type = 'EXECUTE' AND g.consumed_at IS NOT NULL
      AND g.lease_until <= statement_timestamp() AND g.process_identity ~ '^docker:[a-f0-9]{64}$'
      AND NOT EXISTS (SELECT 1 FROM ops.ops_merchant_report_staging s WHERE s.generation_id = g.generation_id)
$$;
REVOKE ALL ON FUNCTION ops.read_expired_docker_worker(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ops.read_expired_docker_worker(uuid) TO ops_recovery_runtime;
