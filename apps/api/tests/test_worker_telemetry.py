import json
import logging
from uuid import uuid4

from app import satellite_worker
from domain.satellite_acquisition import AcquisitionError


def test_failed_attempt_logs_only_safe_job_identity_status_and_duration(
    monkeypatch, caplog
):
    job = {
        "id": uuid4(),
        "attempts": 1,
        "input": "synthetic-private-input-not-for-logs",
    }

    class Repository:
        def heartbeat(self):
            pass

        def claim(self):
            return job

        def fail(self, job, error):
            assert error.code == "provider_network"

    class Provider:
        def close(self):
            pass

    def fail(*args):
        raise AcquisitionError("provider_network", retryable=True)

    monkeypatch.setattr(satellite_worker, "process_acquisition", fail)
    with caplog.at_level(logging.INFO, logger="satellite-acquisition"):
        assert satellite_worker.consume_once(Repository(), Provider, None)
    record = next(
        record
        for record in caplog.records
        if "satellite_job_attempt_finished" in record.message
    )
    event = json.loads(record.message)
    assert event["job_id"] == str(job["id"]) and event["status"] == "retry_pending"
    assert event["duration_ms"] >= 0
    assert job["input"] not in caplog.text
