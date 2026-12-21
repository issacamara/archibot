"""Cloud Tasks over its REST API (no extra dependency): authenticated HTTP tasks.

Each task is a POST to the private worker with an OIDC token for the queue's service
account. Every task carries a dispatch deadline below the 600 s stage lease (the queue
cannot set it; the default would equal the lease). Names are deterministic per
dispatch revision, so a repeated create is ALREADY_EXISTS (409), which counts as
success.
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime

API = "https://cloudtasks.googleapis.com/v2"
SCOPE = "https://www.googleapis.com/auth/cloud-platform"
DISPATCH_DEADLINE = "570s"  # above the 540 s Cloud Run timeout, below the 600 s lease


class TaskQueueError(Exception):
    def __init__(self, status: int):
        super().__init__(f"cloud tasks returned {status}")
        self.status = status


class CloudTasksQueue:
    def __init__(
        self,
        project: str,
        location: str,
        queue: str,
        worker_url: str,
        service_account: str,
        session=None,
    ):
        self._parent = f"projects/{project}/locations/{location}/queues/{queue}"
        self._url = worker_url.rstrip("/")
        self._sa = service_account
        self._session = session

    def _http(self):
        if self._session is None:  # created on first use: no credentials at startup
            import google.auth
            from google.auth.transport.requests import AuthorizedSession

            creds, _ = google.auth.default(scopes=[SCOPE])
            self._session = AuthorizedSession(creds)
        return self._session

    def enqueue(
        self,
        name: str,
        path: str,
        payload: dict,
        schedule_time: datetime | None = None,
    ) -> None:
        task: dict = {
            "name": f"{self._parent}/tasks/{name}",
            "httpRequest": {
                "httpMethod": "POST",
                "url": self._url + path,
                "headers": {"Content-Type": "application/json"},
                "body": base64.b64encode(json.dumps(payload).encode()).decode(),
                "oidcToken": {"serviceAccountEmail": self._sa, "audience": self._url},
            },
        }
        task["dispatchDeadline"] = DISPATCH_DEADLINE
        if schedule_time is not None:
            when = schedule_time.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
            task["scheduleTime"] = when
        r = self._http().post(
            f"{API}/{self._parent}/tasks", json={"task": task}, timeout=10
        )
        if r.status_code == 409:
            return
        if r.status_code >= 300:
            raise TaskQueueError(r.status_code)
