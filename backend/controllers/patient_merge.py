from hashlib import sha256

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from models.audit import AuditAction
from models.patient import Patient
from models.patient_file import PatientFile
from models.record import Payment, TreatmentRecord
from models.users import User, UserRole
from schemas.patient import PatientResponse, ProfileMergePreview, ProfileMergeRequest, ProfileMergeSide
from services.audit_logger import add_audit_event


PROFILE_REFERENCES = (
    (TreatmentRecord, TreatmentRecord.patient_profile_id, "treatments"),
    (Payment, Payment.patient_profile_id, "payments"),
    (PatientFile, PatientFile.patient_id, "documents"),
)
FILL_FIELDS = (
    "full_name", "date_of_birth", "gender", "phone", "address", "emergency_contact_name",
    "emergency_contact_phone", "assigned_doctor_id",
)
NARRATIVE_FIELDS = ("medical_history", "dental_history", "notes")


def _pair(db: Session, target_id: int, user_id: int, source_id: int | None = None) -> tuple[Patient, Patient]:
    query = db.query(Patient)
    if source_id is not None:
        # Match the locks used by profile, ledger and document writes.
        if db.get_bind().dialect.name == "sqlite":
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        profiles = query.filter(Patient.id.in_((target_id, source_id))).order_by(Patient.id).with_for_update().all()
        by_id = {profile.id: profile for profile in profiles}
        target, source = by_id.get(target_id), by_id.get(source_id)
    else:
        target = db.get(Patient, target_id)
        source = query.filter_by(user_id=user_id).first()
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "The walk-in profile was not found.")
    if target.user_id is not None or source is None or source.user_id != user_id:
        raise HTTPException(status.HTTP_409_CONFLICT, "The profiles have changed. Reopen the review before merging.")

    accounts = db.query(User).filter_by(id=user_id, role=UserRole.PATIENT, is_active=True)
    account = (accounts.with_for_update() if source_id is not None else accounts).first()
    if account is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "The portal account is no longer active.")
    return target, source


def _preview(db: Session, target: Patient, source: Patient) -> ProfileMergePreview:
    def describe(profile: Patient) -> ProfileMergeSide:
        return ProfileMergeSide(profile=PatientResponse.model_validate(profile), **{
            key: db.query(model).filter(column == profile.id).count()
            for model, column, key in PROFILE_REFERENCES
        })

    keep, move = describe(target), describe(source)
    revision = sha256(f"{keep.model_dump_json()}\n{move.model_dump_json()}".encode()).hexdigest()
    return ProfileMergePreview(target=keep, source=move, revision=revision)


def preview_merge(db: Session, target_id: int, user_id: int) -> ProfileMergePreview:
    return _preview(db, *_pair(db, target_id, user_id))


def merge_profiles(db: Session, target_id: int, data: ProfileMergeRequest, actor_id: int, ip: str | None) -> PatientResponse:
    target, source = _pair(db, target_id, data.user_id, data.source_profile_id)
    preview = _preview(db, target, source)
    if preview.revision != data.revision:
        raise HTTPException(status.HTTP_409_CONFLICT, "The profiles have changed. Review the latest details before merging.")

    for field in FILL_FIELDS:
        if not getattr(target, field):
            setattr(target, field, getattr(source, field))
    for field in NARRATIVE_FIELDS:
        current, incoming = getattr(target, field), getattr(source, field)
        if incoming and incoming != current:
            setattr(target, field, f"{current}\n\nFrom profile #{source.id}:\n{incoming}" if current else incoming)

    for model, column, _ in PROFILE_REFERENCES:
        db.query(model).filter(column == source.id).update({column: target.id}, synchronize_session=False)
    # Release the unique account link before attaching it to the surviving profile.
    source.user_id = None
    db.flush()
    target.user_id = data.user_id
    add_audit_event(db, AuditAction.UPDATE, "patient_profile_merge", actor_id=actor_id,
                    resource_id=target.id, ip_address=ip, extra={
                        "source_profile_id": source.id, "user_id": data.user_id,
                        "treatments": preview.source.treatments, "payments": preview.source.payments,
                        "documents": preview.source.documents,
                    })
    db.delete(source)
    db.commit()
    db.refresh(target)
    return PatientResponse.model_validate(target)
