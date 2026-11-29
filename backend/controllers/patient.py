from typing import Optional
from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from models.patient import Patient, TreatmentStage
from models.patient_file import PatientFile
from models.audit import AuditAction
from models.record import Payment, TreatmentRecord
from models.users import User, UserRole
from schemas.patient import PatientCreate, PatientResponse, PatientUpdate, PortalAccountCandidate
from services.audit_logger import add_audit_event


CLINICAL_FIELDS = {"medical_history", "dental_history", "treatment_stage"}


def validate_clinical_fields(fields: set[str], actor: User) -> None:
    if fields & CLINICAL_FIELDS and actor.role not in (UserRole.DOCTOR, UserRole.ORTHODONTIST):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only doctors and orthodontists can update clinical details.")


def get_patient_or_404(db: Session, patient_id: int, *, lock: bool = False) -> Patient:
    """Fetch patient by ID or raise 404."""
    query = db.query(Patient).filter(Patient.id == patient_id)
    if lock:
        # SQLite ignores FOR UPDATE. Acquire the write lock before checking the patient.
        if db.get_bind().dialect.name == "sqlite":
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        query = query.with_for_update().populate_existing()
    patient = query.first()
    if not patient:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Patient with ID {patient_id} not found.",
        )
    return patient


def validate_doctor_assignment(db: Session, doctor_id: int | None, actor: User) -> None:
    if actor.role != UserRole.ADMIN:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only administrators can change doctor assignments.")
    if doctor_id is None:
        return

    doctor = db.get(User, doctor_id)
    if doctor is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"Assigned doctor with ID {doctor_id} does not exist.")
    if doctor.role not in (UserRole.DOCTOR, UserRole.ORTHODONTIST) or not doctor.is_active:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Assign an active doctor or orthodontist.")


def create_patient(db: Session, data: PatientCreate, actor: User) -> PatientResponse:
    """Create a new patient record."""
    validate_clinical_fields(data.model_fields_set, actor)
    full_name = data.full_name
    if data.user_id is not None:
        user = db.query(User).filter(User.id == data.user_id).first()
        if not user:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Linked user with ID {data.user_id} does not exist.",
            )

        existing = db.query(Patient).filter(Patient.user_id == data.user_id).first()
        if existing:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="A clinical profile already exists for this user.",
            )
        if full_name is None:
            full_name = user.full_name.strip() or None

    if data.assigned_doctor_id is not None:
        validate_doctor_assignment(db, data.assigned_doctor_id, actor)

    patient = Patient(
        user_id=data.user_id,
        full_name=full_name,
        date_of_birth=data.date_of_birth,
        gender=data.gender,
        phone=data.phone,
        address=data.address,
        emergency_contact_name=data.emergency_contact_name,
        emergency_contact_phone=data.emergency_contact_phone,
        medical_history=data.medical_history,
        dental_history=data.dental_history,
        bite_type=data.bite_type,
        treatment_stage=data.treatment_stage,
        assigned_doctor_id=data.assigned_doctor_id,
        notes=data.notes,
    )
    db.add(patient)
    db.commit()
    db.refresh(patient)
    return PatientResponse.model_validate(patient)


def get_patient_by_id(db: Session, patient_id: int) -> PatientResponse:
    """Retrieve patient record by ID."""
    patient = get_patient_or_404(db, patient_id)
    return PatientResponse.model_validate(patient)


def get_patient_by_user_id(db: Session, user_id: int) -> Optional[PatientResponse]:
    """Retrieve patient record associated with a user ID."""
    patient = db.query(Patient).filter(Patient.user_id == user_id).first()
    if not patient:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No patient profile found for this user account.",
        )
    return PatientResponse.model_validate(patient)


def list_patients(
    db: Session,
    skip: int = 0,
    limit: int = 100,
    stage: Optional[TreatmentStage] = None,
    doctor_id: Optional[int] = None,
) -> list[PatientResponse]:
    """List patients with optional stage and doctor filters."""
    query = db.query(Patient)
    if stage:
        query = query.filter(Patient.treatment_stage == stage)
    if doctor_id:
        query = query.filter(Patient.assigned_doctor_id == doctor_id)
    patients = query.order_by(Patient.created_at.desc(), Patient.id.desc()).offset(skip).limit(limit).all()
    return [PatientResponse.model_validate(p) for p in patients]


def update_patient(db: Session, patient_id: int, data: PatientUpdate, actor: User) -> PatientResponse:
    """Update patient details and clinical history."""
    validate_clinical_fields(data.model_fields_set, actor)
    patient = get_patient_or_404(db, patient_id, lock=True)

    update_dict = data.model_dump(exclude_unset=True)
    for field in ("treatment_stage", "bite_type"):
        if field in update_dict and update_dict[field] is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, f"{field} cannot be empty.")
    if "assigned_doctor_id" in update_dict:
        validate_doctor_assignment(db, data.assigned_doctor_id, actor)

    for field, value in update_dict.items():
        setattr(patient, field, value)

    db.commit()
    db.refresh(patient)
    return PatientResponse.model_validate(patient)


def lookup_portal_account(db: Session, email: str) -> PortalAccountCandidate:
    accounts = db.query(User).filter(
        func.lower(User.email) == email.lower(), User.role == UserRole.PATIENT, User.is_active.is_(True),
    ).limit(2).all()
    if not accounts:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No active patient account matches that email.")
    if len(accounts) > 1:
        raise HTTPException(status.HTTP_409_CONFLICT, "More than one account matches. Ask an administrator to review.")
    return PortalAccountCandidate.model_validate(accounts[0])


def link_portal_account(db: Session, patient_id: int, user_id: int, actor_id: int, ip: str | None) -> PatientResponse:
    patient = get_patient_or_404(db, patient_id, lock=True)
    account = db.query(User).filter_by(id=user_id, role=UserRole.PATIENT, is_active=True).with_for_update().first()
    if account is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Active patient account not found.")
    if patient.user_id == user_id:
        return PatientResponse.model_validate(patient)
    if patient.user_id is not None or db.query(Patient.id).filter_by(user_id=user_id).first():
        raise HTTPException(status.HTTP_409_CONFLICT, "A profile or account is already linked. Ask an administrator to review.")
    patient.user_id = user_id
    add_audit_event(db, AuditAction.UPDATE, "patient_portal_link", actor_id=actor_id,
                    resource_id=patient_id, ip_address=ip, extra={"user_id": user_id})
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "The account is already linked. Ask an administrator to review.")
    db.refresh(patient)
    return PatientResponse.model_validate(patient)


def delete_patient(db: Session, patient_id: int) -> dict:
    """Delete a patient record."""
    patient = get_patient_or_404(db, patient_id, lock=True)
    if db.query(PatientFile.id).filter(PatientFile.patient_id == patient_id).first() is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "This profile has retained patient files and cannot be deleted.")
    if db.query(TreatmentRecord.id).filter_by(patient_profile_id=patient_id).first() or db.query(Payment.id).filter_by(patient_profile_id=patient_id).first():
        raise HTTPException(status.HTTP_409_CONFLICT, "This profile has treatment or payment records and cannot be deleted.")
    db.delete(patient)
    db.commit()
    return {"message": f"Patient {patient_id} deleted successfully."}
