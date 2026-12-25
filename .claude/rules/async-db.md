---
paths:
  - "app/**/*.py"
---

# Keep the sync DB session off the event loop (#48, D15)

The SQLModel `Session` is synchronous, and a write can wait up to `DATABASE_BUSY_TIMEOUT_SECONDS` for a lock. On the event loop, that wait stops every request.

- **A route with no `await` is a plain `def`.** FastAPI runs it, and its `def` dependencies such as `get_session` and `require_developer`, in its threadpool.
- **An `async def` route never uses the `Session` itself.** It awaits only the slow call (LLM, Tavily, GitHub); its DB work goes in sync helpers called as `await run_in_threadpool(helper, session, ...)` (`fastapi.concurrency`). Passing the session to any other call, or calling its methods, counts as using it. See `app/api/evidence.py`.
- **No write transaction is held across an `await`.** The helper before the slow call ends with `release_connection(session)` (`app/web.py`), which commits and gives the connection back to the pool; the result is written by a helper after the call.
- Values that cross the `await` are plain data or already loaded rows: don't touch a lazy relationship or an expired attribute on the loop.

`scripts/check_async_db.py` enforces the first two under `app/`: the pre-commit hook runs it on staged files, and `tests/unit/test_check_async_db.py` on the whole of `app/`. Fix what it reports; don't work around it.
