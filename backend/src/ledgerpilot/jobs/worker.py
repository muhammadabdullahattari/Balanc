"""Separate worker process entrypoint for background jobs, scheduler, and auxiliary pumps."""

import argparse
import logging
import signal
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from ledgerpilot.config import Settings, get_settings
from ledgerpilot.database import build_engine, set_context
from ledgerpilot.jobs import service

logger = logging.getLogger("ledgerpilot.jobs.worker")

JobHandler = Callable[[Session, UUID | None, UUID | None, dict[str, Any]], dict[str, Any] | None]
_REGISTRY: dict[str, JobHandler] = {}

DEFAULT_QUEUES = ["email", "webhook", "default", "ingestion", "quickbooks", "reports", "disposal"]


def register_handler(kind: str, handler: JobHandler) -> None:
    """Register a handler function for a specific background job kind."""
    _REGISTRY[kind] = handler


def get_handler(kind: str) -> JobHandler | None:
    """Look up the registered handler for a job kind."""
    return _REGISTRY.get(kind)


class BackgroundWorker:
    """Unified worker engine polling background queues plus optional scheduler & auxiliary pumps."""

    def __init__(
        self,
        settings: Settings,
        *,
        queues: list[str] | None = None,
        concurrency: int = 4,
        poll_interval: float = 1.0,
        with_scheduler: bool = False,
        engine: Any = None,
    ) -> None:
        self.settings = settings
        self.queues = queues or list(DEFAULT_QUEUES)
        self.concurrency = concurrency
        self.poll_interval = poll_interval
        self.with_scheduler = with_scheduler
        self.worker_token = uuid4()
        self.engine = engine if engine is not None else build_engine(settings)
        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.running = True
        self.jobs_processed = 0
        self.last_error = ""
        self._executor = ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix="JobWorker")
        from ledgerpilot.jobs.handlers import register_default_handlers

        register_default_handlers()

    def stop(self) -> None:
        """Signal the worker to shut down gracefully."""
        self.running = False

    def _write_heartbeat(self, status: str = "running") -> None:
        from ledgerpilot.observability.metrics import record_worker_heartbeat

        record_worker_heartbeat(str(self.worker_token))
        try:
            with self.sessions.begin() as hb_db:
                service.record_worker_heartbeat_db(
                    hb_db,
                    str(self.worker_token),
                    self.queues,
                    self.jobs_processed,
                    status=status,
                    last_error=self.last_error,
                )
        except Exception as exc:
            logger.debug("Worker DB heartbeat skipped: %s", exc)

    def process_one(self, queue: str) -> bool:
        """Claim and execute at most one job from the queue. Returns True if a job was handled."""
        with Session(self.engine) as claim_db:
            job_data = service.claim_job(
                claim_db,
                queue,
                self.worker_token,
                lease_seconds=300,
                concurrency_limit=self.concurrency,
            )
            claim_db.commit()

        if job_data is None:
            return False

        job_id: UUID = job_data["id"]
        business_id: UUID | None = job_data["business_id"]
        created_by: UUID | None = job_data["created_by"]
        kind: str = job_data["kind"]
        payload: dict[str, Any] = job_data.get("payload") or {}
        attempts: int = job_data.get("attempts", 1)
        timeout_sec: int = job_data.get("timeout_seconds", 300)

        handler = get_handler(kind)
        if handler is None:
            with Session(self.engine) as fail_db:
                service.fail_job(
                    fail_db,
                    job_id,
                    self.worker_token,
                    "ERR_UNKNOWN_KIND",
                    f"No worker handler registered for job kind '{kind}'",
                    attempts=attempts,
                )
                fail_db.commit()
            return True

        scrub = kind == "identity_smtp"

        def _execute() -> dict[str, Any] | None:
            with Session(self.engine) as exec_db:
                if business_id is not None and created_by is not None:
                    set_context(exec_db, created_by, business_id)
                elif created_by is not None:
                    set_context(exec_db, created_by)
                res = handler(exec_db, business_id, created_by, payload)
                service.finish_job(
                    exec_db,
                    job_id,
                    self.worker_token,
                    res,
                    scrub_payload=scrub,
                )
                exec_db.commit()
                return res

        future = self._executor.submit(_execute)
        try:
            res = future.result(timeout=timeout_sec)
            self.jobs_processed += 1
            self.last_error = ""
            logger.info(
                "Background job succeeded: id=%s kind=%s queue=%s result=%s",
                job_id,
                kind,
                queue,
                str(res)[:240],
            )
        except TimeoutError:
            self.last_error = f"{kind}:ERR_JOB_TIMEOUT"
            logger.warning(
                "Background job timed out: id=%s kind=%s queue=%s timeout=%ss",
                job_id,
                kind,
                queue,
                timeout_sec,
            )
            with Session(self.engine) as fail_db:
                service.fail_job(
                    fail_db,
                    job_id,
                    self.worker_token,
                    "ERR_JOB_TIMEOUT",
                    f"Job exceeded timeout of {timeout_sec}s",
                    attempts=attempts,
                )
                fail_db.commit()
        except Exception as exc:
            err_code = getattr(exc, "code", "ERR_JOB_EXECUTION")
            err_msg = getattr(exc, "message", str(exc))
            self.last_error = f"{kind}:{err_code}"
            logger.warning(
                "Background job failed: id=%s kind=%s queue=%s attempt=%s code=%s error=%s",
                job_id,
                kind,
                queue,
                attempts,
                err_code,
                str(err_msg)[:240],
            )
            with Session(self.engine) as fail_db:
                service.fail_job(
                    fail_db,
                    job_id,
                    self.worker_token,
                    err_code,
                    err_msg,
                    attempts=attempts,
                )
                fail_db.commit()

        return True

    def _pump_evidence_once(self) -> bool:
        """Peek next pending evidence job across tenants and execute via documents.worker."""
        try:
            with self.sessions.begin() as db:
                row = (
                    db.execute(
                        text("SELECT business_id, actor_id FROM app.peek_next_evidence_target()")
                    )
                    .mappings()
                    .first()
                )
            if row is None:
                return False
            from ledgerpilot.documents.worker import run_once as run_evidence_once

            outcome = run_evidence_once(
                self.settings,
                UUID(str(row["actor_id"])),
                UUID(str(row["business_id"])),
            )
            if outcome.get("processed"):
                self.jobs_processed += 1
                return True
        except Exception as exc:
            logger.warning("Evidence pump step failed: %s", exc)
            self.last_error = f"evidence:{type(exc).__name__}"
        return False

    def _pump_business_email_once(self) -> bool:
        """Peek next due P2 business email reminder and execute via notifications.worker."""
        try:
            with self.sessions.begin() as db:
                row = (
                    db.execute(
                        text(
                            "SELECT business_id, actor_id "
                            "FROM app.peek_next_business_email_target()"
                        )
                    )
                    .mappings()
                    .first()
                )
            if row is None:
                return False
            from ledgerpilot.notifications.worker import run_once as run_notif_once

            outcome = run_notif_once(
                self.settings,
                UUID(str(row["actor_id"])),
                UUID(str(row["business_id"])),
            )
            if outcome.get("processed"):
                self.jobs_processed += 1
                return True
        except Exception as exc:
            logger.warning("Business email pump step failed: %s", exc)
            self.last_error = f"business_email:{type(exc).__name__}"
        return False

    def _pump_ingestion_once(self) -> bool:
        """Lease and process one fair-share ingestion queue item across tenants."""
        try:
            from ledgerpilot.documents.fair_share_queue import process_next_global_ingestion_job

            with self.sessions.begin() as db:
                result = process_next_global_ingestion_job(
                    db,
                    self.settings,
                    worker_id=str(self.worker_token),
                )
            if result is not None:
                self.jobs_processed += 1
                return True
        except Exception as exc:
            logger.warning("Fair-share ingestion pump step failed: %s", exc)
            self.last_error = f"ingestion:{type(exc).__name__}"
        return False

    def _pump_scheduler_once(self) -> int:
        try:
            from ledgerpilot.jobs.scheduler import run_due_scheduled_jobs_once

            ran = run_due_scheduled_jobs_once(self.sessions, self.settings, max_jobs=20)
            self.jobs_processed += ran
            return ran
        except Exception as exc:
            logger.warning("Scheduler pump step failed: %s", exc)
            self.last_error = f"scheduler:{type(exc).__name__}"
            return 0

    def _pump_janitor_once(self) -> None:
        if self.settings.rate_redis_url is not None:
            return
        try:
            from ledgerpilot.observability.janitor import prune_expired_rate_limit_buckets

            with self.sessions.begin() as db:
                prune_expired_rate_limit_buckets(db, window_seconds=3600)
        except Exception as exc:
            if "InsufficientPrivilege" in type(exc).__name__ or "permission denied" in str(exc):
                logger.debug("Rate limit janitor skipped under restricted DB role: %s", exc)
            else:
                logger.warning("Rate limit janitor failed: %s", exc)

    def run(self) -> None:
        """Main worker loop with graceful termination handling and auxiliary pumps."""
        logger.info(
            "Worker %s started on queues=%s concurrency=%d with_scheduler=%s",
            self.worker_token,
            self.queues,
            self.concurrency,
            self.with_scheduler,
        )

        def _handle_signal(signum: int, frame: Any) -> None:
            logger.info("Signal %s received; initiating graceful worker shutdown...", signum)
            self.stop()

        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)

        last_heartbeat = 0.0
        last_scheduler = 0.0
        last_evidence = 0.0
        last_business_email = 0.0
        last_ingestion = 0.0
        last_janitor = 0.0

        try:
            while self.running:
                now_mono = time.monotonic()
                if now_mono - last_heartbeat >= 15.0:
                    self._write_heartbeat("running")
                    last_heartbeat = now_mono

                acted = False
                for q in self.queues:
                    if not self.running:
                        break
                    try:
                        while self.running and self.process_one(q):
                            acted = True
                    except Exception as exc:
                        logger.error("Queue %s poll failed: %s", q, exc)
                        self.last_error = f"queue:{q}:{type(exc).__name__}"

                if self.with_scheduler and self.running:
                    now_mono = time.monotonic()
                    if now_mono - last_ingestion >= 2.0:
                        if self._pump_ingestion_once():
                            acted = True
                        last_ingestion = now_mono
                    if now_mono - last_evidence >= 5.0:
                        if self._pump_evidence_once():
                            acted = True
                        last_evidence = now_mono
                    if now_mono - last_scheduler >= 30.0:
                        if self._pump_scheduler_once() > 0:
                            acted = True
                        last_scheduler = now_mono
                    if now_mono - last_business_email >= 60.0:
                        if self._pump_business_email_once():
                            acted = True
                        last_business_email = now_mono
                    if now_mono - last_janitor >= 3600.0:
                        self._pump_janitor_once()
                        last_janitor = now_mono

                if not acted and self.running:
                    time.sleep(self.poll_interval)
        finally:
            self._write_heartbeat("stopped")
            logger.info("Shutting down worker thread pool...")
            self._executor.shutdown(wait=True, cancel_futures=False)
            self.engine.dispose()
            logger.info("Worker %s gracefully stopped.", self.worker_token)


def main() -> None:
    """CLI entrypoint for running the worker process."""
    parser = argparse.ArgumentParser(description="LedgerPilot Background Job Worker")
    parser.add_argument(
        "--queues",
        default=",".join(DEFAULT_QUEUES),
        help="Comma-separated queue names to poll",
    )
    parser.add_argument(
        "--concurrency",
        type=int,
        default=4,
        help="Maximum concurrent jobs to execute",
    )
    parser.add_argument(
        "--poll-interval",
        type=float,
        default=1.0,
        help="Seconds to sleep when queues are empty",
    )
    parser.add_argument(
        "--with-scheduler",
        action="store_true",
        help="Also run multi-tenant scheduler, evidence, fair-share ingestion, and janitor pumps",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    settings = get_settings()
    queues = [q.strip() for q in args.queues.split(",") if q.strip()]

    worker = BackgroundWorker(
        settings,
        queues=queues,
        concurrency=args.concurrency,
        poll_interval=args.poll_interval,
        with_scheduler=args.with_scheduler,
    )
    worker.run()


if __name__ == "__main__":
    main()
