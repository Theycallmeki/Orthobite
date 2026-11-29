from datetime import date as py_date, datetime as py_datetime
from decimal import Decimal
from typing import Annotated, List, Optional, Dict, Any
from uuid import UUID
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from models.record import PaymentMethod


DownPaymentAmount = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]


class PaymentCreate(BaseModel):
    patient_profile_id: Optional[int] = Field(None, gt=0)
    treatment_record_id: Optional[int] = Field(
        None, description="Optional ID of specific treatment record this payment settles"
    )
    patient_id: Optional[int] = Field(
        None, description="Patient User ID. Inferred from treatment record if omitted"
    )
    amount: Decimal = Field(..., gt=0, description="Payment amount in Philippine Pesos (PHP)")
    payment_date: Optional[py_datetime] = Field(
        None, description="Payment timestamp; defaults to current time if omitted"
    )
    method: PaymentMethod = Field(PaymentMethod.CASH, description="Method: Cash, GCash, Card, Bank Transfer")
    receipt_no: Optional[str] = Field(None, max_length=100, description="Receipt or reference number")
    notes: Optional[str] = Field(None, description="Optional billing or cashier notes")
    consent_signature_base64: Optional[str] = Field(None, max_length=7_000_000)
    reuse_consent_payment_id: Optional[int] = Field(None, gt=0)
    reuse_consent_confirmed: bool = False
    payment_request_id: Optional[UUID] = None


class PaymentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    treatment_record_id: Optional[int] = None
    patient_id: Optional[int]
    patient_profile_id: int
    amount: Decimal
    payment_date: py_datetime
    method: PaymentMethod
    receipt_no: Optional[str] = None
    notes: Optional[str] = None
    has_consent: bool = False
    reversed_at: Optional[py_datetime] = None
    created_at: py_datetime


class PaymentReversalRequest(BaseModel):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class TreatmentRecordCreate(BaseModel):
    patient_id: Optional[int] = Field(None, gt=0, description="Legacy patient user ID")
    patient_profile_id: Optional[int] = Field(None, gt=0)
    doctor_id: Optional[int] = Field(None, description="Doctor or Orthodontist User ID who performed treatment")
    date: Optional[py_date] = Field(None, description="Date of procedure; defaults to today")
    treatment_name: str = Field(..., min_length=1, max_length=255, description="Name of clinical procedure")
    tooth_number: Optional[str] = Field(
        None, max_length=100, description="Specific tooth number(s) (e.g. '14', '16-18', 'Universal 3')"
    )
    value_of_work: Decimal = Field(
        ..., ge=0, description="Agreed total monetary value / fee for this procedure"
    )
    down_payment_amount: Optional[DownPaymentAmount] = None
    signature_url: Optional[str] = Field(
        None, max_length=500, description="URL or relative path to captured patient signature PNG"
    )
    signature_base64: Optional[str] = Field(
        None, description="Base64 encoded PNG signature from frontend drawing canvas"
    )
    notes: Optional[str] = Field(None, description="Detailed clinical observations and doctor notes")


class TreatmentRecordUpdate(BaseModel):
    treatment_name: Optional[str] = Field(None, min_length=1, max_length=255, pattern=r"\S")
    tooth_number: Optional[str] = Field(None, max_length=100)
    value_of_work: Optional[Decimal] = Field(None, ge=0)
    down_payment_amount: Optional[DownPaymentAmount] = None
    doctor_id: Optional[int] = None
    date: Optional[py_date] = None
    signature_url: Optional[str] = Field(None, max_length=500)
    signature_base64: Optional[str] = None
    notes: Optional[str] = None


class TreatmentRecordResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    patient_id: Optional[int]
    patient_profile_id: int
    patient_name: Optional[str] = None
    doctor_id: Optional[int] = None
    doctor_name: Optional[str] = None
    date: py_date
    treatment_name: str
    tooth_number: Optional[str] = None
    value_of_work: Decimal
    down_payment_amount: Optional[Decimal] = None
    total_paid: Decimal = Decimal("0.00")
    balance: Decimal = Decimal("0.00")
    signature_url: Optional[str] = None
    notes: Optional[str] = None
    created_at: py_datetime
    updated_at: Optional[py_datetime] = None
    payments: List[PaymentResponse] = []


class PatientLedgerSummary(BaseModel):
    patient_id: Optional[int]
    patient_profile_id: Optional[int]
    patient_name: str
    patient_email: Optional[str] = None
    patient_phone: Optional[str] = None
    treatments: List[TreatmentRecordResponse]
    all_payments: List[PaymentResponse]
    total_value_of_work: Decimal
    total_amount_paid: Decimal
    balance_due: Decimal


class SignatureUploadRequest(BaseModel):
    signature_data: Optional[str] = Field(None, description="Base64 encoded data URI or string")
    signature_base64: Optional[str] = Field(None, description="Base64 encoded data URI or string")


class SignatureUploadResponse(BaseModel):
    url: str
    signature_url: Optional[str] = None
    filename: str = "signature.png"
    content_type: str = "image/png"
    message: str = "Signature uploaded successfully."

    def __init__(self, **data):
        if "url" in data and "signature_url" not in data:
            data["signature_url"] = data["url"]
        elif "signature_url" in data and "url" not in data:
            data["url"] = data["signature_url"]
        super().__init__(**data)


class ToothMetadata(BaseModel):
    id: int = Field(..., description="Universal Numbering System ID (1 to 32)")
    fdi_number: int = Field(..., description="FDI World Dental Federation Notation (11-48)")
    name: str = Field(..., description="Full anatomical tooth designation")
    arch: str = Field(..., description="'upper' (Maxillary) or 'lower' (Mandibular)")
    quadrant: str = Field(..., description="'upper_right', 'upper_left', 'lower_left', 'lower_right'")
    type: str = Field(..., description="'molar', 'premolar', 'canine', 'incisor'")
    row: int = Field(..., description="Grid row index (0 for upper, 1 for lower)")
    col: int = Field(..., description="Grid column index (0 to 15)")
    x: float = Field(..., description="SVG / Canvas relative X coordinate")
    y: float = Field(..., description="SVG / Canvas relative Y coordinate")
    width: float = Field(..., description="Rectangular width in SVG units")
    height: float = Field(..., description="Rectangular height in SVG units")


class ToothChartTemplateResponse(BaseModel):
    system: str
    layout: str
    total_teeth: int
    canvas_dimensions: Dict[str, float]
    upper_arch: List[ToothMetadata]
    lower_arch: List[ToothMetadata]
    teeth: List[ToothMetadata]
