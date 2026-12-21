# ADR-012 · Durable evaluation and independent grading

Accepted by issacamara for [evaluation v2](https://github.com/issacamara/archibot/pull/87#issuecomment-7895999217). See [SAD](README.md) for requirements and verification.

A 70-question run can span browser sessions and provider resets. Queue one stage at a time through Cloud Tasks to a dedicated Cloud Run worker. Share the existing Python answer pipeline and Firestore quotas with Ask. Persist results before advancing. Use a separate configurable judge with reproducible evidence and owner overrides.

A browser loop loses progress on exit. An in-process background task has no durable dispatch guarantee across instance termination. Manual grading alone increases owner effort. A separate worker adds IAM, queue and cold-start overhead. Index retention consumes storage, and an independent judge can still err. Keep explanations, coverage, human agreement and manual correction visible.

Verify replay, isolation, quota wake-up and evidence retention through AC-021–026. See [contracts](contracts.md) for the crash window around external calls.
