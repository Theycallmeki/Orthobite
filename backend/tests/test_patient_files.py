import json
import base64
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta, timezone
from io import BytesIO
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfWriter
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.schema import CreateSchema, DropSchema

from config.database import Base, get_db, migrate_reschedule_notice_type
from config.record_migration import migrate_record_profiles
from config.settings import settings
from controllers.analytics import get_revenue_report
from controllers.auth import create_access_token
from models.audit import AuditLog
from models.appointment import Appointment, AppointmentStatus
from models.doctor import AvailabilityRule, DoctorProfile, TimeOff
from models.notification import NotificationLog, NotificationStatus, NotificationType
from models.patient import Patient
from models.patient_file import PatientFile, PatientFileVersion
from models.record import PaymentReversal
from models.users import User, UserRole
from routes.patient import router as patient_router
from routes.appointment import router as appointment_router
from routes.doctor import router as doctor_router
from routes.patient_file import router as file_router
from routes.record import router as record_router
from services.brevo import brevo_service
from services.patient_files import MAX_MULTIPART_BODY_BYTES, MAX_PATIENT_FILE_SIZE_BYTES


def png(color: str) -> bytes:
    stream = BytesIO()
    Image.new("RGB", (2, 2), color).save(stream, "PNG")
    return stream.getvalue()


def pdf() -> bytes:
    stream = BytesIO()
    writer = PdfWriter()
    writer.add_blank_page(width=72, height=72)
    writer.write(stream)
    return stream.getvalue()


@pytest.fixture
def clinic(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "SECRET_KEY", "patient-file-integration-test-key")
    postgres_url = os.environ.get("ORTHOBITE_FILES_TEST_POSTGRES_URL")
    schema = f"patient_files_test_{uuid4().hex}"
    if postgres_url:
        engine = create_engine(postgres_url, connect_args={"options": f"-csearch_path={schema}"})
        with engine.begin() as connection:
            connection.execute(CreateSchema(schema))
    else:
        engine = create_engine(f"sqlite:///{tmp_path / 'files.db'}")
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)

    app = FastAPI()
    app.include_router(patient_router)
    app.include_router(appointment_router)
    app.include_router(doctor_router)
    app.include_router(file_router)
    app.include_router(record_router)

    def test_db():
        with session() as db:
            yield db

    app.dependency_overrides[get_db] = test_db
    roles = {
        "admin": UserRole.ADMIN,
        "doctor": UserRole.DOCTOR,
        "ortho": UserRole.ORTHODONTIST,
        "secretary": UserRole.SECRETARY,
        "patient": UserRole.PATIENT,
    }
    with session() as db:
        users = {
            name: User(username=name, email=f"{name}@example.com", full_name=name.title(),
                       hashed_password="unused", role=role)
            for name, role in roles.items()
        }
        db.add_all(users.values())
        db.flush()
        ids = {name: user.id for name, user in users.items()}
        headers = {
            name: {"Authorization": f"Bearer {create_access_token(user.id, user.role.value)}"}
            for name, user in users.items()
        }
        db.commit()

    try:
        with TestClient(app) as client:
            yield client, session, ids, headers
    finally:
        if postgres_url:
            with engine.begin() as connection:
                connection.execute(DropSchema(schema, cascade=True))
        engine.dispose()


def create_profile(client, headers, assigned_doctor_id=None):
    response = client.post("/patients/", headers=headers, json={"assigned_doctor_id": assigned_doctor_id})
    assert response.status_code == 201, response.text
    assert response.json()["user_id"] is None
    return f"/patients/{response.json()['id']}"


def test_walk_in_billing_and_portal_link_keep_one_profile(clinic):
    client, session, ids, headers = clinic
    walk_in = client.post("/patients/", headers=headers["secretary"], json={"full_name": "Walk-in Patient"})
    assert walk_in.status_code == 201
    profile_id = walk_in.json()["id"]
    profile = f"/patients/{profile_id}"
    assert client.patch(profile, headers=headers["admin"], json={"assigned_doctor_id": ids["doctor"]}).status_code == 200
    files = f"{profile}/files"
    scan = client.post(files, headers=headers["doctor"], data={"folder": "xrays"},
                       files={"file": ("scan.png", png("blue"), "image/png")})
    assert scan.status_code == 201
    treatment = client.post("/records/", headers=headers["doctor"], json={
        "patient_profile_id": profile_id, "treatment_name": "Walk-in consultation",
        "value_of_work": "500.00", "down_payment_amount": "100.00",
    })
    assert treatment.status_code == 201
    assert treatment.json()["patient_id"] is None
    treatment_id = treatment.json()["id"]
    payment_data = {"amount": "125.00", "patient_profile_id": profile_id, "payment_request_id": str(uuid4()),
                    "consent_signature_base64": base64.b64encode(png("red")).decode()}
    pay_url = f"/records/{treatment_id}/payments"
    payment = client.post(pay_url, headers=headers["secretary"], json=payment_data)
    assert payment.status_code == 201, payment.text
    payment_id = payment.json()["id"]
    ledger = f"/records/profiles/{profile_id}/ledger"
    assert client.get(ledger, headers=headers["patient"]).status_code == 403
    before = client.get(ledger, headers=headers["doctor"]).json()
    assert float(before["balance_due"]) == 375

    lookup = client.post("/patients/portal-account/lookup", headers=headers["secretary"], json={"email": "patient@example.com"})
    assert lookup.status_code == 200 and lookup.json()["id"] == ids["patient"]
    link = {"user_id": ids["patient"], "identity_verified": True}
    assert client.post(f"{profile}/portal-account", headers=headers["doctor"], json=link).status_code == 403
    assert client.post(f"{profile}/portal-account", headers=headers["secretary"], json={**link, "identity_verified": False}).status_code == 422
    for _ in range(2):
        response = client.post(f"{profile}/portal-account", headers=headers["secretary"], json=link)
        assert response.status_code == 200 and response.json()["id"] == profile_id
    duplicate = create_profile(client, headers["secretary"])
    assert client.post(f"{duplicate}/portal-account", headers=headers["secretary"], json=link).status_code == 409
    assert client.get(duplicate, headers=headers["admin"]).json()["user_id"] is None

    portal_ledger = client.get(f"/records/patient/{ids['patient']}/ledger", headers=headers["patient"])
    assert portal_ledger.status_code == 200
    after = portal_ledger.json()
    assert after["patient_profile_id"] == profile_id
    assert after["balance_due"] == before["balance_due"]
    assert after["treatments"][0]["id"] == treatment_id
    assert after["all_payments"][0]["id"] == payment_id
    assert client.get(f"/records/payments/{payment_id}/consent", headers=headers["patient"]).content == png("red")
    assert client.post(pay_url, headers=headers["secretary"], json=payment_data).json()["id"] == payment_id
    assert client.get(files, headers=headers["doctor"]).json()[0]["id"] == scan.json()["id"]
    with session() as db:
        events = db.query(AuditLog).filter_by(resource="patient_portal_link", resource_id=profile_id).all()
        assert len(events) == 1 and events[0].actor_id == ids["secretary"]


def test_appointment_reschedule_uses_open_clinic_slots_and_role_rules(clinic, monkeypatch):
    client, session, ids, headers = clinic
    engine = session.kw["bind"]
    if engine.dialect.name == "postgresql":
        with engine.begin() as connection:
            connection.exec_driver_sql("ALTER TYPE notificationtype RENAME VALUE 'RESCHEDULE_NOTICE' TO 'OLD_TEST_VALUE'")
        migrate_reschedule_notice_type(engine)
        migrate_reschedule_notice_type(engine)

    emails = []

    def send_email(recipient, name, subject, body):
        emails.append((recipient, subject, body))
        if len(emails) == 2:
            return {"status": "failed", "detail": "Test delivery failure"}
        return {"status": "simulated", "message_id": "sim-reschedule"}

    monkeypatch.setattr(brevo_service, "send_email", send_email)
    day = (datetime.now(timezone.utc) + timedelta(days=7)).date()
    with session() as db:
        doctor = DoctorProfile(user_id=ids["doctor"])
        db.add(doctor)
        db.flush()
        doctor_id = doctor.id
        db.add(AvailabilityRule(doctor_id=doctor_id, day_of_week=day.weekday(), start_time=time(9),
                                end_time=time(13), slot_duration_minutes=30))
        db.add(TimeOff(doctor_id=doctor_id, start_datetime=datetime.combine(day, time(11, 30)),
                       end_datetime=datetime.combine(day, time(12))))
        db.commit()

    def booking(start):
        response = client.post("/appointments/", headers=headers["patient"], json={
            "doctor_id": doctor_id, "start_time": f"{day}T{start}:00", "reason_for_visit": "Follow-up",
        })
        assert response.status_code == 201, response.text
        return response.json()["id"]

    appointment_id = booking("10:00")
    booking("11:00")
    url = f"/appointments/{appointment_id}/reschedule"
    assert client.patch(url, headers=headers["patient"], json={"start_time": f"{day}T11:00:00"}).status_code == 409
    assert not emails
    result = client.patch(url, headers=headers["patient"], json={"start_time": f"{day}T02:30:00Z"})
    assert result.status_code == 200, result.text
    assert result.json()["id"] == appointment_id and result.json()["status"] == "pending"
    assert result.json()["formatted_time"] == "10:30 AM - 11:00 AM"
    assert result.json()["reason_for_visit"] == "Follow-up"
    assert emails[0][:2] == ("patient@example.com", "OrthoBite appointment rescheduled")
    assert "Previous time:</strong>" in emails[0][2] and "10:00 AM to 10:30 AM" in emails[0][2]
    assert "New time:</strong>" in emails[0][2] and "10:30 AM to 11:00 AM" in emails[0][2]
    assert "Philippine time" in emails[0][2]
    assert client.patch(url, headers=headers["patient"], json={"start_time": f"{day}T10:30:00"}).status_code == 200
    assert len(emails) == 1

    availability = client.get(f"/doctors/{doctor_id}/availability", params={"month": str(day)[:7]}).json()
    slots = next(item["slots"] for item in availability["days"] if item["date"] == str(day))
    by_time = {slot["formatted_time"]: slot["is_available"] for slot in slots}
    assert by_time["10:00 AM"] and not by_time["10:30 AM"]
    assert not by_time["11:30 AM"]
    assert client.patch(url, headers=headers["patient"], json={"start_time": f"{day}T11:30:00"}).status_code == 409

    with session() as db:
        db.get(Appointment, appointment_id).status = AppointmentStatus.CONFIRMED
        db.commit()
    change = {"start_time": f"{day}T12:00:00", "end_time": f"{day}T12:30:00"}
    assert client.patch(url, headers=headers["patient"], json=change).status_code == 403
    result = client.patch(url, headers=headers["secretary"], json=change)
    assert result.status_code == 200 and result.json()["status"] == "confirmed"
    assert result.json()["formatted_time"] == "12:00 PM - 12:30 PM"
    with session() as db:
        logs = db.query(NotificationLog).filter_by(appointment_id=appointment_id, type=NotificationType.RESCHEDULE_NOTICE).order_by(NotificationLog.id).all()
        assert [log.status for log in logs] == [NotificationStatus.SIMULATED, NotificationStatus.FAILED]
        assert logs[0].sent_at and logs[1].sent_at is None and logs[1].error_message == "Test delivery failure"
        db.get(Appointment, appointment_id).status = AppointmentStatus.NO_SHOW
        db.commit()
    assert client.patch(url, headers=headers["secretary"], json=change).status_code == 400
    assert len(emails) == 2


def test_treatment_corrections_are_role_limited_and_audited(clinic):
    client, session, ids, headers = clinic
    profile_id = create_profile(client, headers["doctor"]).rsplit("/", 1)[-1]
    created = client.post("/records/", headers=headers["doctor"], json={
        "patient_profile_id": int(profile_id), "treatment_name": "Initial procedure", "value_of_work": "500",
        "down_payment_amount": "100", "tooth_number": "11", "notes": "Initial note",
    })
    assert created.status_code == 201
    record_id = created.json()["id"]
    url = f"/records/{record_id}"
    correction = {"treatment_name": "Corrected procedure", "tooth_number": None, "date": "2026-11-12", "notes": "Corrected note"}
    for role in ("secretary", "admin", "patient"):
        assert client.patch(url, headers=headers[role], json=correction).status_code == 403
    assert client.patch(url, headers=headers["doctor"], json={"treatment_name": "   "}).status_code == 422
    assert client.patch(url, headers=headers["doctor"], json=correction).status_code == 200
    assert client.patch(url, headers=headers["ortho"], json={"notes": None}).status_code == 200
    ledger = client.get(f"/records/profiles/{profile_id}/ledger", headers=headers["doctor"]).json()
    record = ledger["treatments"][0]
    assert record["id"] == record_id and record["treatment_name"] == "Corrected procedure"
    assert record["date"] == "2026-11-12" and record["tooth_number"] is None and record["notes"] is None
    assert float(record["value_of_work"]) == 500 and float(record["down_payment_amount"]) == 100
    with session() as db:
        edits = db.query(AuditLog).filter_by(resource="treatment_record", resource_id=record_id, action="UPDATE").all()
        assert {event.actor_id for event in edits} == {ids["doctor"], ids["ortho"]}
        assert all(event.timestamp for event in edits)
        assert set(next(event for event in edits if event.actor_id == ids["doctor"]).extra["changed_fields"]) == set(correction)


def test_admin_merge_preserves_both_profiles_records(clinic):
    client, session, ids, headers = clinic
    admin, doctor, secretary = (headers[role] for role in ("admin", "doctor", "secretary"))
    walk_in = client.post("/patients/", headers=admin, json={
        "full_name": "Walk-in patient", "assigned_doctor_id": ids["doctor"],
    }).json()["id"]
    linked = client.post("/patients/", headers=admin, json={
        "user_id": ids["patient"], "phone": "09171234567",
    }).json()["id"]
    records = []
    payments = []
    files = []
    for profile_id in (walk_in, linked):
        clinical = client.patch(f"/patients/{profile_id}", headers=doctor, json={"medical_history": f"History {profile_id}"})
        assert clinical.status_code == 200
        treatment = client.post("/records/", headers=doctor, json={
            "patient_profile_id": profile_id, "treatment_name": f"Treatment {profile_id}",
            "value_of_work": "500", "down_payment_amount": "100",
        })
        assert treatment.status_code == 201
        record_id = treatment.json()["id"]
        records.append(record_id)
        payment = client.post(f"/records/{record_id}/payments", headers=secretary, json={
            "amount": "125", "payment_request_id": str(uuid4()),
            "consent_signature_base64": base64.b64encode(png("red")).decode(),
        })
        assert payment.status_code == 201
        payments.append(payment.json()["id"])
        file = client.post(f"/patients/{profile_id}/files", headers=admin, data={"folder": "other"},
                           files={"file": ("scan.png", png("blue"), "image/png")})
        assert file.status_code == 201
        files.append(file.json()["id"])

    url = f"/patients/{walk_in}/portal-account/merge"
    params = {"user_id": ids["patient"]}
    assert client.get(url, params=params, headers=secretary).status_code == 403
    preview = client.get(url, params=params, headers=admin).json()
    assert preview["target"]["profile"]["id"] == walk_in
    assert preview["source"]["profile"]["id"] == linked
    assert preview["source"]["documents"] == 1
    payload = {**params, "source_profile_id": linked, "revision": preview["revision"], "identity_verified": True}
    assert client.post(url, headers=secretary, json=payload).status_code == 403
    assert client.post(url, headers=admin, json={**payload, "identity_verified": False}).status_code == 422
    assert client.patch(f"/patients/{linked}", headers=secretary, json={"phone": "09171234568"}).status_code == 200
    assert client.post(url, headers=admin, json=payload).status_code == 409
    assert client.get(f"/patients/{linked}", headers=admin).status_code == 200

    payload["revision"] = client.get(url, params=params, headers=admin).json()["revision"]
    merged = client.post(url, headers=admin, json=payload)
    assert merged.status_code == 200, merged.text
    profile = merged.json()
    assert (profile["id"], profile["user_id"], profile["assigned_doctor_id"]) == (walk_in, ids["patient"], ids["doctor"])
    assert profile["full_name"] == "Walk-in patient" and profile["phone"] == "09171234568"
    assert f"History {linked}" in profile["medical_history"] and f"History {walk_in}" in profile["medical_history"]
    assert client.get(f"/patients/{linked}", headers=admin).status_code == 404
    ledger = client.get(f"/records/patient/{ids['patient']}/ledger", headers=headers["patient"]).json()
    assert float(ledger["balance_due"]) == 750
    assert {entry["id"] for entry in ledger["treatments"]} == set(records)
    assert all(float(entry["down_payment_amount"]) == 100 for entry in ledger["treatments"])
    assert {entry["id"] for entry in ledger["all_payments"]} == set(payments)
    assert client.get(f"/records/payments/{payments[1]}/consent", headers=headers["patient"]).content == png("red")
    assert {file["id"] for file in client.get(f"/patients/{walk_in}/files", headers=doctor).json()} == set(files)
    with session() as db:
        event = db.query(AuditLog).filter_by(resource="patient_profile_merge", resource_id=walk_in).one()
        assert event.actor_id == ids["admin"] and event.extra["source_profile_id"] == linked


def test_payment_reversal_preserves_consent_and_reopens_balance(clinic):
    client, session, ids, headers = clinic
    profile_id = client.post("/patients/", headers=headers["admin"], json={"user_id": ids["patient"]}).json()["id"]
    record_id = client.post("/records/", headers=headers["doctor"], json={
        "patient_profile_id": profile_id, "treatment_name": "Consultation", "value_of_work": "500", "down_payment_amount": "100",
    }).json()["id"]
    signature = png("red")
    payment = client.post(f"/records/{record_id}/payments", headers=headers["secretary"], json={
        "amount": "125", "receipt_no": "R-100", "payment_request_id": str(uuid4()),
        "consent_signature_base64": base64.b64encode(signature).decode(),
    })
    assert payment.status_code == 201 and payment.json()["reversed_at"] is None
    payment_id = payment.json()["id"]
    path = f"/records/payments/{payment_id}/reversal"
    data = {"reason": "Entered twice"}
    for role in ("secretary", "doctor", "patient"):
        assert client.post(path, headers=headers[role], json=data).status_code == 403
    assert client.post(path, headers=headers["admin"], json={"reason": "  "}).status_code == 422
    first = client.post(path, headers=headers["admin"], json=data)
    assert first.status_code == 200 and first.json()["reversed_at"]
    assert client.post(path, headers=headers["admin"], json=data).json() == first.json()
    assert client.post(path, headers=headers["admin"], json={"reason": "Another reason"}).status_code == 409

    clinic_ledger = client.get(f"/records/profiles/{profile_id}/ledger", headers=headers["doctor"]).json()
    portal_ledger = client.get(f"/records/patient/{ids['patient']}/ledger", headers=headers["patient"]).json()
    assert clinic_ledger == portal_ledger
    assert float(portal_ledger["balance_due"]) == 500 and float(portal_ledger["total_amount_paid"]) == 0
    record = portal_ledger["treatments"][0]
    assert float(record["total_paid"]) == 0 and float(record["down_payment_amount"]) == 100
    assert record["payments"][0]["receipt_no"] == "R-100" and record["payments"][0]["reversed_at"]
    assert client.get(f"/records/payments/{payment_id}/consent", headers=headers["patient"]).content == signature
    assert client.delete(f"/records/{record_id}", headers=headers["admin"]).status_code == 409
    with session() as db:
        audit = db.query(AuditLog).filter_by(resource="payment_reversal", resource_id=payment_id).one()
        assert audit.actor_id == ids["admin"] and audit.timestamp and audit.extra["reason"] == data["reason"]
        report = get_revenue_report(db)
        assert report.grand_total_collected == 0 and report.grand_outstanding == 500


def test_legacy_record_migration_preserves_balances_and_references(clinic):
    _, session, ids, _ = clinic
    engine = session.kw["bind"]
    with session() as db:
        other = User(username="legacy", email="legacy@example.com", full_name="Legacy Patient",
                     hashed_password="unused", role=UserRole.PATIENT)
        db.add(other)
        db.flush()
        other_id = other.id
        profile = Patient(user_id=ids["patient"], full_name="Existing Profile")
        db.add(profile)
        db.flush()
        profile_id = profile.id
        db.commit()

    with engine.begin() as connection:
        for table in ("payment_reversals", "payment_captures", "treatment_payment_terms", "payments", "treatment_records"):
            connection.exec_driver_sql(f"DROP TABLE {table}")
        connection.exec_driver_sql("""
            CREATE TABLE treatment_records (id INTEGER PRIMARY KEY, patient_id INTEGER NOT NULL REFERENCES users(id),
            date DATE, value_of_work NUMERIC(12,2), signature_url VARCHAR(500))
        """)
        connection.exec_driver_sql("CREATE INDEX ix_treatment_records_patient_date ON treatment_records (patient_id, date)")
        connection.exec_driver_sql("""
            CREATE TABLE payments (id INTEGER PRIMARY KEY, patient_id INTEGER NOT NULL REFERENCES users(id),
            treatment_record_id INTEGER REFERENCES treatment_records(id), payment_date TIMESTAMP, amount NUMERIC(12,2))
        """)
        connection.exec_driver_sql("CREATE INDEX ix_payments_patient_date ON payments (patient_id, payment_date)")
        PaymentReversal.__table__.create(connection)
        connection.exec_driver_sql("""
            CREATE TABLE payment_captures (payment_id INTEGER PRIMARY KEY REFERENCES payments(id) ON DELETE CASCADE,
            media_type VARCHAR(30))
        """)
        connection.exec_driver_sql(f"INSERT INTO treatment_records VALUES (71, {ids['patient']}, '2026-01-01', 500, '/legacy.png')")
        connection.exec_driver_sql(f"INSERT INTO payments VALUES (81, {ids['patient']}, 71, '2026-01-01', 125)")
        connection.exec_driver_sql(f"INSERT INTO payments VALUES (82, {other_id}, NULL, '2026-01-01', 75)")
        connection.exec_driver_sql("INSERT INTO payment_captures VALUES (81, 'image/png')")

    migrate_record_profiles(engine)
    migrate_record_profiles(engine)
    with engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT id, patient_profile_id, signature_url FROM treatment_records").one() == (71, profile_id, "/legacy.png")
        assert connection.exec_driver_sql("SELECT value_of_work - (SELECT SUM(amount) FROM payments WHERE treatment_record_id = 71) FROM treatment_records").scalar() == 375
        assert connection.exec_driver_sql("SELECT payment_id, media_type FROM payment_captures").one() == (81, "image/png")
        assert connection.exec_driver_sql("SELECT patients.full_name FROM payments JOIN patients ON patients.id = payments.patient_profile_id WHERE payments.id = 82").scalar() == "Legacy Patient"


def test_file_lifecycle_and_retention(clinic):
    client, session, ids, headers = clinic
    profile = create_profile(client, headers["admin"], ids["doctor"])
    files = f"{profile}/files"
    original = png("red")
    uploaded = client.post(files, headers=headers["doctor"], data={"folder": "xrays"},
                           files={"file": ("panoramic.png", original, "application/octet-stream")})
    assert uploaded.status_code == 201, uploaded.text
    item = uploaded.json()
    file_id = item["id"]
    file_url = f"{files}/{file_id}"
    assert item["media_type"] == "image/png"
    assert item["uploaded_by_name"] == "Doctor"
    assert item["size_bytes"] == len(original)
    assert item["display_name"] == "panoramic.png"
    assert datetime.fromisoformat(item["created_at"]).tzinfo is not None

    edited = client.patch(file_url, headers=headers["doctor"], json={
        "display_name": "Panorámic X-ray.png", "folder": "other", "description": "Baseline",
    })
    assert edited.status_code == 200, edited.text
    assert edited.json()["description"] == "Baseline"
    assert client.get(files, headers=headers["doctor"], params={"folder": "xrays"}).json() == []
    listed = client.get(files, headers=headers["doctor"], params={"folder": "other"})
    assert listed.json() == [edited.json()]
    assert listed.headers["cache-control"] == "private, no-store"

    preview = client.get(f"{file_url}/content", headers=headers["doctor"], params={"preview": True})
    assert preview.content == original
    assert preview.headers["cache-control"] == "private, no-store"
    assert preview.headers["content-disposition"].startswith("inline;")
    assert "Panor%C3%A1mic%20X-ray.png" in preview.headers["content-disposition"]

    document = pdf()
    replaced = client.post(f"{file_url}/versions", headers=headers["doctor"],
                           files={"file": ("consent.pdf", document, "application/pdf")})
    assert replaced.status_code == 201, replaced.text
    assert replaced.json()["version"] == 2
    download = client.get(f"{file_url}/content?preview=true", headers=headers["doctor"])
    assert download.content == document
    assert download.headers["content-type"] == "application/pdf"
    assert download.headers["content-disposition"].startswith("attachment;")
    assert "Panor%C3%A1mic%20X-ray.pdf" in download.headers["content-disposition"]

    assert client.delete(file_url, headers=headers["doctor"]).status_code == 204
    assert client.get(files, headers=headers["doctor"]).json() == []
    assert client.get(f"{file_url}/content", headers=headers["admin"]).status_code == 404
    assert client.delete(profile, headers=headers["admin"]).status_code == 409

    with session() as db:
        assert db.get(PatientFile, file_id).deleted_by_id == ids["doctor"]
        assert db.get(PatientFileVersion, (file_id, 1)).content == original
        assert db.get(PatientFileVersion, (file_id, 2)).content == document
        audit = db.scalars(select(AuditLog).where(AuditLog.resource == "patient_file").order_by(AuditLog.id)).all()
        assert [event.action.value for event in audit] == ["CREATE", "UPDATE", "READ", "UPDATE", "READ", "DELETE"]
        assert {event.actor_id for event in audit} == {ids["doctor"]}
        assert {event.extra["patient_id"] for event in audit} == {item["patient_id"]}


def test_access_uses_current_assignment_and_patient_id(clinic):
    client, _, ids, headers = clinic
    profile = create_profile(client, headers["admin"])
    files = f"{profile}/files"
    assert client.get(files).status_code == 401
    assert client.get(files, headers=headers["admin"]).json() == []
    for name in ("doctor", "ortho", "secretary", "patient"):
        assert client.get(files, headers=headers[name]).status_code == 403

    change = {"assigned_doctor_id": ids["doctor"]}
    assert client.post("/patients/", headers=headers["doctor"], json=change).status_code == 403
    assert client.patch(profile, headers=headers["doctor"], json=change).status_code == 403
    assert client.patch(profile, headers=headers["admin"], json={
        "assigned_doctor_id": ids["secretary"],
    }).status_code == 422
    assert client.patch(profile, headers=headers["secretary"], json={"notes": "Follow-up"}).status_code == 200
    assert client.patch(profile, headers=headers["admin"], json=change).status_code == 200

    upload = {"file": ("xray.png", png("red"), "image/png")}
    original = client.post(files, headers=headers["doctor"], data={"folder": "xrays"}, files=upload)
    assert original.status_code == 201, original.text
    file_id = original.json()["id"]
    other = create_profile(client, headers["admin"], ids["doctor"])
    assert client.get(f"{other}/files/{file_id}/content", headers=headers["doctor"]).status_code == 404
    assert client.delete(f"{other}/files/{file_id}", headers=headers["doctor"]).status_code == 404
    assert client.delete(other, headers=headers["admin"]).status_code == 200

    assert client.patch(profile, headers=headers["admin"], json={"assigned_doctor_id": ids["ortho"]}).status_code == 200
    assert client.get(f"{files}/{file_id}/content", headers=headers["doctor"]).status_code == 403
    assert client.post(files, headers=headers["doctor"], data={"folder": "xrays"}, files=upload).status_code == 403
    assert client.get(f"{files}/{file_id}/content", headers=headers["ortho"]).status_code == 200


def test_invalid_uploads_leave_current_version_available(clinic):
    client, _, ids, headers = clinic
    profile = create_profile(client, headers["admin"], ids["doctor"])
    files = f"{profile}/files"
    actor = headers["doctor"]
    valid = pdf()
    response = client.post(files, headers=actor, data={"folder": "contracts-consent"},
                           files={"file": ("contract.pdf", valid, "application/pdf")})
    assert response.status_code == 201, response.text
    file_url = f"{files}/{response.json()['id']}"

    for invalid, code in ((b"%PDF-1.7\nfake\n%%EOF", 400), (b"", 400),
                          (b"X" * (MAX_PATIENT_FILE_SIZE_BYTES + 1), 413),
                          (b"X" * MAX_MULTIPART_BODY_BYTES, 413)):
        rejected = client.post(f"{file_url}/versions", headers=actor,
                               files={"file": ("replacement.pdf", invalid, "application/pdf")})
        assert rejected.status_code == code, rejected.text
    for invalid_name in ("../contract.pdf", " ", None):
        assert client.patch(file_url, headers=actor, json={"display_name": invalid_name}).status_code == 422
    assert client.patch(file_url, headers=actor, json={"description": "Invalid\x00note"}).status_code == 422
    description = "\U0001F4C4" * 2000
    updated = client.patch(file_url, headers={**actor, "Content-Type": "application/json"},
                           content=json.dumps({"description": description}))
    assert updated.status_code == 200
    assert updated.json()["description"] == description
    invalid_form = client.post(files, headers=actor, data={"folder": "xrays", "display_name": "../xray.png"},
                               files={"file": ("xray.png", png("red"), "image/png")})
    assert invalid_form.status_code == 422
    assert client.get(files, headers=actor).json()[0]["version"] == 1
    assert client.get(f"{file_url}/content", headers=actor).content == valid


def test_concurrent_replacements_preserve_both_versions(clinic):
    client, session, ids, headers = clinic
    profile = create_profile(client, headers["admin"], ids["doctor"])
    files = f"{profile}/files"
    actor = headers["doctor"]
    upload = client.post(files, headers=actor, data={"folder": "xrays"},
                         files={"file": ("original.png", png("red"), "image/png")})
    assert upload.status_code == 201, upload.text
    file_id = upload.json()["id"]
    replacements = {png("blue"), png("green")}

    def replace(content):
        return client.post(f"{files}/{file_id}/versions", headers=actor,
                           files={"file": ("replacement.png", content, "image/png")})

    with ThreadPoolExecutor(max_workers=2) as workers:
        responses = list(workers.map(replace, replacements))
    assert [response.status_code for response in responses] == [201, 201]
    assert {response.json()["version"] for response in responses} == {2, 3}
    with session() as db:
        assert {db.get(PatientFileVersion, (file_id, n)).content for n in (2, 3)} == replacements
