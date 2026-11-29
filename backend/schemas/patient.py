from pydantic import BaseModel, EmailStr, Field, StringConstraints
from typing import Annotated, Literal, Optional
from datetime import date, datetime
from models.patient import TreatmentStage, BiteType
from schemas.user import UserResponse


PatientName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]


class PatientBase(BaseModel):
    full_name: Optional[str] = None
    date_of_birth: Optional[date] = None
    gender: Optional[str] = Field(None, max_length=20)
    phone: Optional[str] = Field(None, max_length=50)
    address: Optional[str] = Field(None, max_length=500)
    emergency_contact_name: Optional[str] = Field(None, max_length=255)
    emergency_contact_phone: Optional[str] = Field(None, max_length=50)
    medical_history: Optional[str] = None
    dental_history: Optional[str] = None
    bite_type: BiteType = BiteType.NORMAL
    treatment_stage: TreatmentStage = TreatmentStage.CONSULTATION
    assigned_doctor_id: Optional[int] = None
    notes: Optional[str] = None


class PatientCreate(PatientBase):
    full_name: Optional[PatientName] = None
    user_id: Optional[int] = None


class PatientUpdate(BaseModel):
    full_name: Optional[PatientName] = None
    date_of_birth: Optional[date] = None
    gender: Optional[str] = Field(None, max_length=20)
    phone: Optional[str] = Field(None, max_length=50)
    address: Optional[str] = Field(None, max_length=500)
    emergency_contact_name: Optional[str] = Field(None, max_length=255)
    emergency_contact_phone: Optional[str] = Field(None, max_length=50)
    medical_history: Optional[str] = None
    dental_history: Optional[str] = None
    bite_type: Optional[BiteType] = None
    treatment_stage: Optional[TreatmentStage] = None
    assigned_doctor_id: Optional[int] = None
    notes: Optional[str] = None


class PatientResponse(PatientBase):
    id: int
    user_id: Optional[int] = None
    created_at: datetime
    updated_at: Optional[datetime] = None
    user: Optional[UserResponse] = None
    assigned_doctor: Optional[UserResponse] = None

    model_config = {"from_attributes": True}


class PortalAccountLookup(BaseModel):
    email: EmailStr


class PortalAccountCandidate(BaseModel):
    id: int
    full_name: str
    email: EmailStr

    model_config = {"from_attributes": True}


class PortalAccountLink(BaseModel):
    user_id: int = Field(gt=0)
    identity_verified: Literal[True]


class ProfileMergeSide(BaseModel):
    profile: PatientResponse
    treatments: int
    payments: int
    documents: int


class ProfileMergePreview(BaseModel):
    target: ProfileMergeSide
    source: ProfileMergeSide
    revision: str


class ProfileMergeRequest(PortalAccountLink):
    source_profile_id: int = Field(gt=0)
    revision: str = Field(min_length=64, max_length=64)
