"""Identity email uses the Celery queue only when a broker is configured."""

from pydantic import SecretStr

from ledgerpilot.config import Settings
from ledgerpilot.identity import mail, service


def staging(**values: object) -> Settings:
    return Settings(_env_file=None, app_env="local", **values).model_copy(
        update={"app_env": "staging"}
    )


def test_without_a_broker_mail_is_sent_directly_and_celery_is_not_tried(monkeypatch) -> None:
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(mail, "deliver", lambda _s, to, purpose, _t: sent.append((to, purpose)))
    from ledgerpilot.identity import tasks

    attempts: list[object] = []
    monkeypatch.setattr(
        tasks.send_verification_email_task, "delay", lambda *a, **_k: attempts.append(a)
    )
    service.dispatch_identity_email(staging(), "person@example.com", "reset", "token")
    assert attempts == []
    assert sent == [("person@example.com", "reset")]


def test_with_a_broker_mail_is_queued(monkeypatch) -> None:
    queued: list[str] = []
    from ledgerpilot.identity import tasks

    monkeypatch.setattr(
        tasks.send_verification_email_task, "delay", lambda to, purpose, _t: queued.append(purpose)
    )
    monkeypatch.setattr(mail, "deliver", lambda *_a: (_ for _ in ()).throw(AssertionError()))
    settings = staging(celery_broker_url=SecretStr("redis://broker.internal:6379/0"))
    service.dispatch_identity_email(settings, "person@example.com", "verify", "token")
    assert queued == ["verify"]
