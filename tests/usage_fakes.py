"""In-memory archivist.quota.UsageStore with the same atomic reserve rule."""

import threading


class FakeUsageStore:
    def __init__(self):
        self.days: dict[str, dict[str, int]] = {}
        self._lock = threading.Lock()
        self.fail = None

    def reserve(self, day, scope, total_limit, scope_limit):
        if self.fail:
            raise self.fail
        with self._lock:
            doc = self.days.setdefault(day, {})
            total, used = doc.get("total", 0), doc.get(scope, 0)
            if total >= total_limit or (
                scope_limit is not None and used >= scope_limit
            ):
                return False
            doc["total"], doc[scope] = total + 1, used + 1
            return True

    def read(self, day):
        doc = self.days.get(day, {})
        return {k: doc.get(k, 0) for k in ("total", "interactive", "evaluation")}
