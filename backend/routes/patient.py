from typing import Optional
from fastapi import APIRouter, Depends, Request, status, HTTPException
from sqlalchemy.orm import Session

import controllers.patient as patient_controller
from controllers.patient_merge import merge_profiles, preview_merge
from config.database import get_db
from dependencies import get_current_user, require_admin, require_secretary, require_staff
from models.patient import TreatmentStage
from models.users import User, UserRole
from schemas.patient import PatientCreate, PatientResponse, PatientUpdate, PortalAccountCandidate, PortalAccountLookup, PortalAccountLink
from schemas.patient import ProfileMergePreview, ProfileMergeRequest

router = APIRouter(prefix="/patients", tags=["Patients"])


@router.post("/portal-account/lookup", response_model=PortalAccountCandidate)
def lookup_portal_account(data: PortalAccountLookup, db: Session = Depends(get_db), _: User = Depends(require_secretary)):
    return patient_controller.lookup_portal_account(db, data.email)


@router.post("/{patient_id}/portal-account", response_model=PatientResponse)
def link_portal_account(patient_id: int, data: PortalAccountLink, request: Request,
                        db: Session = Depends(get_db), actor: User = Depends(require_secretary)):
    return patient_controller.link_portal_account(db, patient_id, data.user_id, actor.id,
                                                  request.client.host if request.client else None)


@router.get("/{patient_id}/portal-account/merge", response_model=ProfileMergePreview)
def preview_portal_profile_merge(patient_id: int, user_id: int, db: Session = Depends(get_db),
                                 _: User = Depends(require_admin)):
    return preview_merge(db, patient_id, user_id)


@router.post("/{patient_id}/portal-account/merge", response_model=PatientResponse)
def merge_portal_profiles(patient_id: int, data: ProfileMergeRequest, request: Request,
                          db: Session = Depends(get_db), actor: User = Depends(require_admin)):
    return merge_profiles(db, patient_id, data, actor.id, request.client.host if request.client else None)


@router.post(
    "/",
    response_model=PatientResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create patient clinical profile (Staff only)",
)
def create_patient(
    data: PatientCreate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_staff),
):
    """Create a new patient clinical profile and record."""
    return patient_controller.create_patient(db, data, current_user)


@router.get(
    "/",
    response_model=list[PatientResponse],
    summary="List patient records (Staff only)",
)
def list_patients(
    skip: int = 0,
    limit: int = 100,
    stage: Optional[TreatmentStage] = None,
    doctor_id: Optional[int] = None,
    db: Session = Depends(get_db),
    _: User = Depends(require_staff),
):
    """Retrieve list of patients with optional filtering by treatment stage or doctor."""
    return patient_controller.list_patients(
        db, skip=skip, limit=limit, stage=stage, doctor_id=doctor_id
    )


@router.get(
    "/me",
    response_model=PatientResponse,
    summary="Get current patient's clinical profile",
)
def get_my_patient_profile(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Retrieve the clinical profile of the authenticated patient."""
    return patient_controller.get_patient_by_user_id(db, current_user.id)


@router.get(
    "/{patient_id}",
    response_model=PatientResponse,
    summary="Get patient details by ID",
)
def get_patient_by_id(
    patient_id: int,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Retrieve patient record by ID. Accessible by staff or the patient themselves."""
    patient = patient_controller.get_patient_or_404(db, patient_id)
    is_staff = current_user.role in (UserRole.ADMIN, UserRole.ORTHODONTIST, UserRole.SECRETARY)
    if not is_staff and patient.user_id != current_user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have permission to view this patient profile.",
        )
    return PatientResponse.model_validate(patient)


@router.patch(
    "/{patient_id}",
    response_model=PatientResponse,
    summary="Update patient record (Staff only)",
)
def update_patient(
    patient_id: int,
    data: PatientUpdate,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_staff),
):
    """Update patient details. Doctor assignment changes require an administrator."""
    return patient_controller.update_patient(db, patient_id, data, current_user)


@router.delete(
    "/{patient_id}",
    summary="Delete patient record (Admin only)",
)
def delete_patient(
    patient_id: int,
    db: Session = Depends(get_db),
    _: User = Depends(require_admin),
):
    """Delete a patient record."""
    return patient_controller.delete_patient(db, patient_id)
