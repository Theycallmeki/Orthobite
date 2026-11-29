import { apiClient } from './api'
import type { AxiosResponse } from 'axios'
import type { UserResponse } from './auth'

export const treatmentStages = ['consultation', 'scanning', 'planning', 'active_treatment', 'retention', 'completed'] as const
export type TreatmentStage = typeof treatmentStages[number]

export interface PatientProfileDetails {
  full_name?: string | null
  date_of_birth?: string | null
  gender?: string | null
  phone?: string | null
  address?: string | null
  emergency_contact_name?: string | null
  emergency_contact_phone?: string | null
  medical_history?: string | null
  dental_history?: string | null
  treatment_stage?: TreatmentStage
  assigned_doctor_id?: number | null
}

export interface PatientResponse extends PatientProfileDetails {
  id: number
  user_id?: number
  bite_type?: string
  notes?: string | null
  user?: UserResponse | null
  assigned_doctor?: UserResponse | null
}

export interface PortalAccountCandidate {
  id: number
  full_name: string
  email: string
}

export interface ProfileMergeSide {
  profile: PatientResponse
  treatments: number
  payments: number
  documents: number
}

export interface ProfileMergePreview {
  target: ProfileMergeSide
  source: ProfileMergeSide
  revision: string
}

export const patientsApi = {
  listPatients(params?: {
    skip?: number
    limit?: number
    doctor_id?: number
  }): Promise<AxiosResponse<PatientResponse[]>> {
    return apiClient.get('/patients/', { params })
  },

  getPatientById(id: number): Promise<AxiosResponse<PatientResponse>> {
    return apiClient.get(`/patients/${id}`)
  },

  createPatient(details: PatientProfileDetails): Promise<AxiosResponse<PatientResponse>> {
    return apiClient.post('/patients/', details)
  },

  updatePatient(id: number, details: PatientProfileDetails): Promise<AxiosResponse<PatientResponse>> {
    return apiClient.patch(`/patients/${id}`, details)
  },

  lookupPortalAccount(email: string): Promise<AxiosResponse<PortalAccountCandidate>> {
    return apiClient.post('/patients/portal-account/lookup', { email })
  },

  linkPortalAccount(profileId: number, userId: number): Promise<AxiosResponse<PatientResponse>> {
    return apiClient.post(`/patients/${profileId}/portal-account`, { user_id: userId, identity_verified: true })
  },

  previewPortalMerge(profileId: number, userId: number): Promise<AxiosResponse<ProfileMergePreview>> {
    return apiClient.get(`/patients/${profileId}/portal-account/merge`, { params: { user_id: userId } })
  },

  mergePortalProfiles(profileId: number, userId: number, preview: ProfileMergePreview): Promise<AxiosResponse<PatientResponse>> {
    return apiClient.post(`/patients/${profileId}/portal-account/merge`, {
      user_id: userId, identity_verified: true, source_profile_id: preview.source.profile.id, revision: preview.revision,
    })
  },
}

export default patientsApi
