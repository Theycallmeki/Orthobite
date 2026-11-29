import base64
import os
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Dict, Any, List, Optional
from fastapi import HTTPException, UploadFile, status
from sqlalchemy.exc import IntegrityError
from sqlalchemy.dialects.postgresql import insert as postgres_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from config.settings import settings
from models.audit import AuditAction
from models.patient import Patient, TreatmentStage, BiteType
from controllers.patient import get_patient_or_404
from models.record import Payment, PaymentCapture, PaymentMethod, PaymentReversal, TreatmentPaymentTerms, TreatmentRecord
from models.users import User, UserRole
from schemas.record import (
    PatientLedgerSummary,
    PaymentCreate,
    PaymentResponse,
    ToothChartTemplateResponse,
    ToothMetadata,
    TreatmentRecordCreate,
    TreatmentRecordResponse,
    TreatmentRecordUpdate,
)
from services.audit_logger import add_audit_event, log_event
from services.images import validate_image_bytes


TWO_PLACES = Decimal("0.01")


def _quantize_money(val: Any) -> Decimal:
    """Ensure consistent 2-decimal place precision."""
    if val is None:
        return Decimal("0.00")
    if not isinstance(val, Decimal):
        val = Decimal(str(val))
    return val.quantize(TWO_PLACES)


def resolve_record_profile(db: Session, profile_id: int | None, user_id: int | None) -> Patient:
    if profile_id is not None:
        profile = get_patient_or_404(db, profile_id, lock=True)
        if user_id is not None and profile.user_id != user_id:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Patient account does not match the clinical profile.")
        return profile
    if user_id is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Choose a patient profile.")
    user = db.get(User, user_id)
    if user is None or user.role != UserRole.PATIENT:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Patient account not found.")
    profile = db.query(Patient).filter_by(user_id=user_id).first()
    if profile is not None:
        return get_patient_or_404(db, profile.id, lock=True)
    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else postgres_insert
    db.execute(insert(Patient).values(
        user_id=user.id, full_name=user.full_name.strip() or None, phone=user.phone,
        treatment_stage=TreatmentStage.CONSULTATION, bite_type=BiteType.NORMAL,
    ).on_conflict_do_nothing(index_elements=[Patient.user_id]))
    return db.query(Patient).filter_by(user_id=user_id).with_for_update().one()


def profile_name(profile: Patient) -> str:
    return profile.full_name or (profile.user.full_name if profile.user else f"Patient #{profile.id}")


def compute_treatment_record_response(
    record: TreatmentRecord, payments: Optional[List[Payment]] = None
) -> TreatmentRecordResponse:
    """
    Format a single treatment record with dynamically calculated total_paid
    and remaining balance for that specific procedure.
    """
    if payments is None:
        record_payments = record.payments or []
    else:
        record_payments = [p for p in payments if p.treatment_record_id == record.id]

    val_of_work = _quantize_money(record.value_of_work)
    paid = _quantize_money(sum((p.amount for p in record_payments if p.reversal is None), Decimal("0.00")))
    bal = _quantize_money(val_of_work - paid)

    payment_responses = [PaymentResponse.model_validate(p) for p in record_payments]

    return TreatmentRecordResponse(
        id=record.id,
        patient_id=record.patient_id,
        patient_profile_id=record.patient_profile_id,
        patient_name=profile_name(record.patient_profile),
        doctor_id=record.doctor_id,
        doctor_name=record.doctor.full_name if record.doctor else None,
        date=record.date,
        treatment_name=record.treatment_name,
        tooth_number=record.tooth_number,
        value_of_work=val_of_work,
        down_payment_amount=record.payment_terms.down_payment_amount if record.payment_terms else None,
        total_paid=paid,
        balance=bal,
        signature_url=record.signature_url,
        notes=record.notes,
        created_at=record.created_at,
        updated_at=record.updated_at,
        payments=payment_responses,
    )


def compute_patient_ledger_summary(
    db: Session,
    profile: Patient | None,
    actor_id: Optional[int] = None,
    ip_address: Optional[str] = None,
    account: User | None = None,
) -> PatientLedgerSummary:
    """
    Calculates dynamic ledger balances on the fly across all treatments and payments.
    Prevents balance drift by aggregating directly from raw financial transactions.
    """
    profile_id = profile.id if profile else None
    user = profile.user if profile else account

    treatments = (
        db.query(TreatmentRecord)
        .filter(TreatmentRecord.patient_profile_id == profile_id)
        .order_by(TreatmentRecord.date.desc(), TreatmentRecord.id.desc())
        .all()
    )

    all_payments = (
        db.query(Payment)
        .filter(Payment.patient_profile_id == profile_id)
        .order_by(Payment.payment_date.desc(), Payment.id.desc())
        .all()
    )


    total_val = _quantize_money(sum((t.value_of_work for t in treatments), Decimal("0.00")))
    total_paid = _quantize_money(sum((p.amount for p in all_payments if p.reversal is None), Decimal("0.00")))
    balance_due = _quantize_money(total_val - total_paid)

    treatment_responses = [
        compute_treatment_record_response(t, all_payments) for t in treatments
    ]
    payment_responses = [PaymentResponse.model_validate(p) for p in all_payments]

    summary = PatientLedgerSummary(
        patient_id=user.id if user else None,
        patient_profile_id=profile_id,
        patient_name=profile_name(profile) if profile else (user.full_name if user else "Patient"),
        patient_email=user.email if user else None,
        patient_phone=(profile.phone if profile else None) or (user.phone if user else None),
        treatments=treatment_responses,
        all_payments=payment_responses,
        total_value_of_work=total_val,
        total_amount_paid=total_paid,
        balance_due=balance_due,
    )


    log_event(
        db=db,
        action=AuditAction.READ,
        resource="patient_ledger",
        actor_id=actor_id,
        resource_id=profile_id,
        ip_address=ip_address,
    )

    return summary


def _decode_signature_base64(signature_data: str) -> bytes:
    if not signature_data:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Signature data cannot be empty.",
        )

    if "," in signature_data:
        _, base64_str = signature_data.split(",", 1)
    else:
        base64_str = signature_data

    try:
        decoded_bytes = base64.b64decode(base64_str)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid base64 signature encoding: {e}",
        )
    return decoded_bytes


def save_signature_base64(signature_data: str) -> str:
    decoded_bytes = _decode_signature_base64(signature_data)
    ext = validate_image_bytes(decoded_bytes)

    os.makedirs(settings.SIGNATURES_DIR, exist_ok=True)
    filename = f"sig_{uuid.uuid4().hex}{ext}"
    filepath = os.path.join(settings.SIGNATURES_DIR, filename)

    with open(filepath, "wb") as f:
        f.write(decoded_bytes)

    return f"/{settings.SIGNATURES_DIR}/{filename}".replace("\\", "/")


async def save_signature_file(file: UploadFile) -> str:
    if not file.filename:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded signature has no filename.")

    content = await file.read()
    ext = validate_image_bytes(content)

    os.makedirs(settings.SIGNATURES_DIR, exist_ok=True)
    filename = f"sig_{uuid.uuid4().hex}{ext}"
    filepath = os.path.join(settings.SIGNATURES_DIR, filename)

    with open(filepath, "wb") as f:
        f.write(content)

    return f"/{settings.SIGNATURES_DIR}/{filename}".replace("\\", "/")


def _require_payment_for_consent(data: TreatmentRecordCreate | TreatmentRecordUpdate) -> None:
    if data.signature_url is not None or data.signature_base64 is not None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Patient consent can be added when the secretary records a payment.",
        )


def _validate_down_payment(amount: Optional[Decimal], charge: Decimal) -> None:
    if amount is not None and amount > charge:
        raise HTTPException(status_code=422, detail="The down payment cannot exceed the treatment charge.")


def create_treatment_record(
    db: Session,
    data: TreatmentRecordCreate,
    actor_id: Optional[int] = None,
    ip_address: Optional[str] = None,
) -> TreatmentRecordResponse:
    """Creates a new digital treatment entry in the patient ledger."""

    _require_payment_for_consent(data)
    charge = _quantize_money(data.value_of_work)
    _validate_down_payment(data.down_payment_amount, charge)
    profile = resolve_record_profile(db, data.patient_profile_id, data.patient_id)


    if data.doctor_id is not None:
        doctor = db.query(User).filter(User.id == data.doctor_id).first()
        if not doctor:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Doctor user with ID {data.doctor_id} not found.",
            )

    record_date = data.date or date.today()

    record = TreatmentRecord(
        patient_profile=profile,
        doctor_id=data.doctor_id,
        date=record_date,
        treatment_name=data.treatment_name.strip(),
        tooth_number=data.tooth_number.strip() if data.tooth_number else None,
        value_of_work=charge,
        notes=data.notes,
    )
    if data.down_payment_amount:
        record.payment_terms = TreatmentPaymentTerms(down_payment_amount=data.down_payment_amount)
    db.add(record)
    db.commit()
    db.refresh(record)

    log_event(
        db=db,
        action=AuditAction.CREATE,
        resource="treatment_record",
        actor_id=actor_id,
        resource_id=record.id,
        ip_address=ip_address,
        extra={"treatment_name": record.treatment_name, "patient_profile_id": record.patient_profile_id},
    )

    return compute_treatment_record_response(record)


def get_treatment_record_or_404(db: Session, record_id: int, *, lock: bool = False) -> TreatmentRecord:
    if lock and db.get_bind().dialect.name == "sqlite":
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    query = db.query(TreatmentRecord).filter(TreatmentRecord.id == record_id).populate_existing()
    record = (query.with_for_update(of=TreatmentRecord) if lock else query).first()
    if not record:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Treatment record with ID {record_id} not found.",
        )
    return record


def update_treatment_record(
    db: Session,
    record_id: int,
    data: TreatmentRecordUpdate,
    actor_id: Optional[int] = None,
    ip_address: Optional[str] = None,
) -> TreatmentRecordResponse:
    """Updates an existing treatment record entry."""
    _require_payment_for_consent(data)
    record = get_treatment_record_or_404(db, record_id, lock=True)
    changes_terms = "down_payment_amount" in data.model_fields_set
    down_payment = record.payment_terms.down_payment_amount if record.payment_terms else None
    if changes_terms:
        down_payment = data.down_payment_amount
    charge = _quantize_money(data.value_of_work) if data.value_of_work is not None else record.value_of_work
    _validate_down_payment(down_payment, charge)
    if changes_terms:
        if not down_payment:
            record.payment_terms = None
        elif record.payment_terms:
            record.payment_terms.down_payment_amount = down_payment
        else:
            record.payment_terms = TreatmentPaymentTerms(down_payment_amount=down_payment)

    if data.treatment_name is not None:
        record.treatment_name = data.treatment_name.strip()
    if "tooth_number" in data.model_fields_set:
        record.tooth_number = (data.tooth_number or "").strip() or None
    if data.value_of_work is not None:
        record.value_of_work = _quantize_money(data.value_of_work)
    if data.doctor_id is not None:
        doctor = db.query(User).filter(User.id == data.doctor_id).first()
        if not doctor:
            raise HTTPException(status_code=404, detail="Doctor user not found.")
        record.doctor_id = data.doctor_id
    if data.date is not None:
        record.date = data.date
    if "notes" in data.model_fields_set:
        record.notes = (data.notes or "").strip() or None
    add_audit_event(
        db=db,
        action=AuditAction.UPDATE,
        resource="treatment_record",
        actor_id=actor_id,
        resource_id=record_id,
        ip_address=ip_address,
        extra={"changed_fields": list(data.model_dump(exclude_unset=True).keys())},
    )
    db.commit()
    db.refresh(record)

    return compute_treatment_record_response(record)


def delete_treatment_record(
    db: Session,
    record_id: int,
    actor_id: Optional[int] = None,
    ip_address: Optional[str] = None,
) -> Dict[str, Any]:
    record = get_treatment_record_or_404(db, record_id, lock=True)
    if any(payment.reversal is not None for payment in record.payments):
        raise HTTPException(status.HTTP_409_CONFLICT, "This treatment has a reversed payment and must be retained.")
    db.delete(record)
    db.commit()

    log_event(
        db=db,
        action=AuditAction.DELETE,
        resource="treatment_record",
        actor_id=actor_id,
        resource_id=record_id,
        ip_address=ip_address,
    )

    return {"message": f"Treatment record {record_id} deleted successfully."}


def create_payment(
    db: Session,
    data: PaymentCreate,
    record_id_param: Optional[int] = None,
    actor_id: Optional[int] = None,
    ip_address: Optional[str] = None,
) -> PaymentResponse:
    """
    Records downpayment, installment, or balance settlement.
    Links to a specific treatment record and patient.
    """
    treatment_id = record_id_param or data.treatment_record_id
    if record_id_param is not None and data.treatment_record_id not in (None, record_id_param):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Treatment record does not match the payment request.")
    if treatment_id is not None:
        treatment_record = get_treatment_record_or_404(db, treatment_id)
        profile = get_patient_or_404(db, treatment_record.patient_profile_id, lock=True)
        treatment_record = get_treatment_record_or_404(db, treatment_id, lock=db.get_bind().dialect.name != "sqlite")
        if treatment_record.patient_profile_id != profile.id:
            raise HTTPException(status.HTTP_409_CONFLICT, "The treatment profile changed. Reload the ledger and try again.")
        if data.patient_profile_id not in (None, profile.id) or data.patient_id not in (None, profile.user_id):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Patient does not match the treatment record owner.")
    else:
        profile = resolve_record_profile(db, data.patient_profile_id, data.patient_id)

    payment = Payment(
        treatment_record_id=treatment_id,
        patient_profile_id=profile.id,
        amount=_quantize_money(data.amount),
        payment_date=data.payment_date or datetime.now(),
        method=data.method,
        receipt_no=data.receipt_no.strip() if data.receipt_no else None,
        notes=data.notes,
    )
    request_id = str(data.payment_request_id) if data.payment_request_id else None
    if request_id:
        payment.capture = PaymentCapture(
            request_id=request_id,
            reused_from_payment_id=data.reuse_consent_payment_id,
        )
        if data.consent_signature_base64 is not None:
            image_data = _decode_signature_base64(data.consent_signature_base64)
            extension = validate_image_bytes(image_data)
            payment.capture.image_data = image_data
            payment.capture.media_type = "image/jpeg" if extension == ".jpg" else f"image/{extension[1:]}"

        previous = db.get(PaymentCapture, request_id)
        if previous is not None:
            return _replay_payment(previous, payment)

        if data.reuse_consent_payment_id is not None:
            source = db.get(Payment, data.reuse_consent_payment_id)
            if source is None or source.patient_profile_id != profile.id or not source.has_consent:
                raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No saved signature was found for this patient.")
            payment.capture.image_data = source.capture.image_data
            payment.capture.media_type = source.capture.media_type

    db.add(payment)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        previous = db.get(PaymentCapture, request_id) if request_id else None
        if previous is not None:
            return _replay_payment(previous, payment)
        raise
    db.refresh(payment)

    log_event(
        db=db,
        action=AuditAction.CREATE,
        resource="payment",
        actor_id=actor_id,
        resource_id=payment.id,
        ip_address=ip_address,
        extra={
            "amount": str(payment.amount),
            "method": payment.method.value if payment.method else None,
            "patient_profile_id": payment.patient_profile_id,
            "has_consent": payment.has_consent,
            "reused_from_payment_id": data.reuse_consent_payment_id,
        },
    )

    return PaymentResponse.model_validate(payment)


def _replay_payment(previous: PaymentCapture, requested: Payment) -> PaymentResponse:
    payment = previous.payment
    if (
        payment.treatment_record_id != requested.treatment_record_id
        or payment.patient_profile_id != requested.patient_profile_id
        or payment.amount != requested.amount
        or payment.method != requested.method
        or payment.receipt_no != requested.receipt_no
        or payment.notes != requested.notes
        or previous.reused_from_payment_id != requested.capture.reused_from_payment_id
        or (previous.reused_from_payment_id is None and previous.image_data != requested.capture.image_data)
    ):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This payment was already submitted. Review the patient ledger.")
    return PaymentResponse.model_validate(payment)


def get_payment_or_404(db: Session, payment_id: int) -> Payment:
    payment = db.query(Payment).filter(Payment.id == payment_id).first()
    if not payment:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Payment with ID {payment_id} not found.",
        )
    return payment


def reverse_payment(db: Session, payment_id: int, reason: str, actor_id: int, ip_address: str | None) -> PaymentResponse:
    sqlite = db.get_bind().dialect.name == "sqlite"
    if sqlite:
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
    payment = get_payment_or_404(db, payment_id)
    # Lock the treatment first, matching treatment deletion's lock order.
    if not sqlite and payment.treatment_record_id is not None:
        get_treatment_record_or_404(db, payment.treatment_record_id, lock=True)
    payment = db.query(Payment).filter_by(id=payment_id).populate_existing().with_for_update(of=Payment).first()
    if payment is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Payment not found.")
    if payment.reversal is not None:
        if payment.reversal.reason == reason and payment.reversal.actor_id == actor_id:
            return PaymentResponse.model_validate(payment)
        raise HTTPException(status.HTTP_409_CONFLICT, "This payment has already been reversed.")

    payment.reversal = PaymentReversal(actor_id=actor_id, reason=reason)
    add_audit_event(db, AuditAction.UPDATE, "payment_reversal", actor_id=actor_id, resource_id=payment.id,
                    ip_address=ip_address, extra={"reason": reason, "amount": str(payment.amount),
                                                   "patient_profile_id": payment.patient_profile_id})
    db.commit()
    db.refresh(payment)
    return PaymentResponse.model_validate(payment)


TOOTH_DEFINITIONS = [

    (1, 18, "Maxillary Right Third Molar (Wisdom)", "upper", "upper_right", "molar", 0, 0),
    (2, 17, "Maxillary Right Second Molar", "upper", "upper_right", "molar", 0, 1),
    (3, 16, "Maxillary Right First Molar", "upper", "upper_right", "molar", 0, 2),
    (4, 15, "Maxillary Right Second Premolar", "upper", "upper_right", "premolar", 0, 3),
    (5, 14, "Maxillary Right First Premolar", "upper", "upper_right", "premolar", 0, 4),
    (6, 13, "Maxillary Right Canine", "upper", "upper_right", "canine", 0, 5),
    (7, 12, "Maxillary Right Lateral Incisor", "upper", "upper_right", "incisor", 0, 6),
    (8, 11, "Maxillary Right Central Incisor", "upper", "upper_right", "incisor", 0, 7),
    (9, 21, "Maxillary Left Central Incisor", "upper", "upper_left", "incisor", 0, 8),
    (10, 22, "Maxillary Left Lateral Incisor", "upper", "upper_left", "incisor", 0, 9),
    (11, 23, "Maxillary Left Canine", "upper", "upper_left", "canine", 0, 10),
    (12, 24, "Maxillary Left First Premolar", "upper", "upper_left", "premolar", 0, 11),
    (13, 25, "Maxillary Left Second Premolar", "upper", "upper_left", "premolar", 0, 12),
    (14, 26, "Maxillary Left First Molar", "upper", "upper_left", "molar", 0, 13),
    (15, 27, "Maxillary Left Second Molar", "upper", "upper_left", "molar", 0, 14),
    (16, 28, "Maxillary Left Third Molar (Wisdom)", "upper", "upper_left", "molar", 0, 15),


    (32, 48, "Mandibular Right Third Molar (Wisdom)", "lower", "lower_right", "molar", 1, 0),
    (31, 47, "Mandibular Right Second Molar", "lower", "lower_right", "molar", 1, 1),
    (30, 46, "Mandibular Right First Molar", "lower", "lower_right", "molar", 1, 2),
    (29, 45, "Mandibular Right Second Premolar", "lower", "lower_right", "premolar", 1, 3),
    (28, 44, "Mandibular Right First Premolar", "lower", "lower_right", "premolar", 1, 4),
    (27, 43, "Mandibular Right Canine", "lower", "lower_right", "canine", 1, 5),
    (26, 42, "Mandibular Right Lateral Incisor", "lower", "lower_right", "incisor", 1, 6),
    (25, 41, "Mandibular Right Central Incisor", "lower", "lower_right", "incisor", 1, 7),
    (24, 31, "Mandibular Left Central Incisor", "lower", "lower_left", "incisor", 1, 8),
    (23, 32, "Mandibular Left Lateral Incisor", "lower", "lower_left", "incisor", 1, 9),
    (22, 33, "Mandibular Left Canine", "lower", "lower_left", "canine", 1, 10),
    (21, 34, "Mandibular Left First Premolar", "lower", "lower_left", "premolar", 1, 11),
    (20, 35, "Mandibular Left Second Premolar", "lower", "lower_left", "premolar", 1, 12),
    (19, 36, "Mandibular Left First Molar", "lower", "lower_left", "molar", 1, 13),
    (18, 37, "Mandibular Left Second Molar", "lower", "lower_left", "molar", 1, 14),
    (17, 38, "Mandibular Left Third Molar (Wisdom)", "lower", "lower_left", "molar", 1, 15),
]


def generate_tooth_chart_template() -> ToothChartTemplateResponse:
    """
    Generates rectangular coordinate and layout metadata for the 32 adult permanent teeth.
    Allows frontend SVG/Canvas components to highlight individual teeth, multi-tooth
    bridges, and quadrant procedures cleanly.
    """
    cell_width = 56.0
    cell_height = 80.0
    col_gap = 6.0
    arch_gap = 36.0
    padding_x = 20.0
    padding_y = 20.0

    teeth_metadata: List[ToothMetadata] = []

    for item in TOOTH_DEFINITIONS:
        tooth_id, fdi, name, arch, quad, t_type, row, col = item
        x_pos = padding_x + col * (cell_width + col_gap)
        y_pos = padding_y + row * (cell_height + arch_gap)

        teeth_metadata.append(
            ToothMetadata(
                id=tooth_id,
                fdi_number=fdi,
                name=name,
                arch=arch,
                quadrant=quad,
                type=t_type,
                row=row,
                col=col,
                x=round(x_pos, 2),
                y=round(y_pos, 2),
                width=cell_width,
                height=cell_height,
            )
        )

    total_width = padding_x * 2 + 16 * cell_width + 15 * col_gap
    total_height = padding_y * 2 + 2 * cell_height + arch_gap

    upper = [t for t in teeth_metadata if t.arch == "upper"]
    lower = [t for t in teeth_metadata if t.arch == "lower"]

    return ToothChartTemplateResponse(
        system="Universal Numbering System & FDI Notation",
        layout="Dual-Arch Rectangular Grid Matrix (16x2)",
        total_teeth=32,
        canvas_dimensions={
            "viewBox_width": round(total_width, 2),
            "viewBox_height": round(total_height, 2),
            "cell_width": cell_width,
            "cell_height": cell_height,
            "arch_gap": arch_gap,
            "col_gap": col_gap,
        },
        upper_arch=upper,
        lower_arch=lower,
        teeth=teeth_metadata,
    )
