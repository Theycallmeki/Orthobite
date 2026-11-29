<script setup lang="ts">
import { ref, useId } from 'vue'
import { isAxiosError } from 'axios'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'
import { patientsApi, type PatientResponse, type PortalAccountCandidate, type ProfileMergePreview } from '@/api/patient'
import { patientName } from '@/composables/useClinicPatientSelection'
import { useAuthStore } from '@/stores/auth'

const props = defineProps<{ patient: PatientResponse }>()
const emit = defineEmits<{ close: []; linked: [patient: PatientResponse]; merged: [patient: PatientResponse, sourceId: number] }>()
const auth = useAuthStore()
const emailId = useId()
const email = ref('')
const candidate = ref<PortalAccountCandidate | null>(null)
const verified = ref(false)
const lookingUp = ref(false)
const linking = ref(false)
const error = ref('')
const conflict = ref(false)
const preview = ref<ProfileMergePreview | null>(null)
const mergeConfirmed = ref(false)

function resetCandidate() {
  candidate.value = null
  verified.value = false
  error.value = ''
  conflict.value = false
  preview.value = null
  mergeConfirmed.value = false
}

function showError(err: unknown, fallback: string) {
  const detail = isAxiosError(err) ? err.response?.data?.detail : undefined
  error.value = typeof detail === 'string' ? detail : fallback
}

async function lookup() {
  if (lookingUp.value || linking.value || !email.value.trim()) return
  resetCandidate()
  lookingUp.value = true
  try {
    const { data } = await patientsApi.lookupPortalAccount(email.value.trim())
    candidate.value = data
  } catch (err) {
    showError(err, 'Could not look up the account. Check the email and try again.')
  } finally {
    lookingUp.value = false
  }
}

async function link() {
  if (!candidate.value || !verified.value || linking.value) return
  linking.value = true
  error.value = ''
  try {
    const { data } = await patientsApi.linkPortalAccount(props.patient.id, candidate.value.id)
    emit('linked', data)
  } catch (err) {
    showError(err, 'Could not link the account. Try again.')
    conflict.value = isAxiosError(err) && err.response?.status === 409
  } finally {
    linking.value = false
  }
}

async function reviewMerge() {
  if (!candidate.value || lookingUp.value || linking.value) return
  error.value = ''
  mergeConfirmed.value = false
  lookingUp.value = true
  try {
    const { data } = await patientsApi.previewPortalMerge(props.patient.id, candidate.value.id)
    preview.value = data
  } catch (err) {
    showError(err, 'Could not load the profiles for review.')
  } finally {
    lookingUp.value = false
  }
}

async function merge() {
  const reviewed = preview.value
  if (!candidate.value || !reviewed || !mergeConfirmed.value || linking.value) return
  linking.value = true
  error.value = ''
  try {
    const { data } = await patientsApi.mergePortalProfiles(props.patient.id, candidate.value.id, reviewed)
    emit('merged', data, reviewed.source.profile.id)
  } catch (err) {
    showError(err, 'Could not merge the profiles. Try again.')
    preview.value = null
    mergeConfirmed.value = false
  } finally {
    linking.value = false
  }
}
</script>

<template>
  <Dialog :visible="true" modal header="Link portal account" :closable="!linking" :close-on-escape="!linking"
    class="w-[calc(100%-2rem)]" :class="preview ? 'max-w-3xl' : 'max-w-md'" @update:visible="emit('close')">
    <div class="space-y-4">
      <p class="text-sm">Patient profile <strong>{{ patientName(patient) }} · #{{ patient.id }}</strong></p>
      <form v-if="!preview" class="space-y-2" @submit.prevent="lookup">
        <label :for="emailId" class="app-form-label">Portal account email</label>
        <input :id="emailId" v-model="email" type="email" required :disabled="lookingUp || linking"
          class="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" @input="resetCandidate" />
        <Button type="submit" label="Find account" outlined size="small" :loading="lookingUp" :disabled="linking" />
      </form>
      <div v-if="candidate" class="space-y-3 rounded-lg bg-slate-50 p-3 text-sm">
        <p class="break-all"><strong>{{ candidate.full_name }}</strong><br />{{ candidate.email }}</p>
        <label v-if="!preview" class="flex items-start gap-2">
          <input v-model="verified" type="checkbox" class="mt-0.5" :disabled="linking" />
          <span>I verified that this portal account belongs to this patient.</span>
        </label>
      </div>
      <template v-if="preview">
        <div class="grid gap-3 sm:grid-cols-2">
          <section v-for="side in [preview.target, preview.source]" :key="side.profile.id" class="min-w-0 rounded-lg border border-slate-200 p-3 text-sm">
            <h3 class="font-semibold">{{ side === preview.target ? 'Keep walk-in profile' : 'Merge portal profile' }}</h3>
            <p class="mt-1 wrap-anywhere">{{ patientName(side.profile) }} · #{{ side.profile.id }}</p>
            <div class="mt-2 space-y-1 wrap-anywhere">
              <div>Date of birth <strong>{{ side.profile.date_of_birth || '—' }}</strong></div>
              <div>Phone <strong>{{ side.profile.phone || side.profile.user?.phone || '—' }}</strong></div>
              <div>Address <strong>{{ side.profile.address || '—' }}</strong></div>
              <div>Treating doctor <strong>{{ side.profile.assigned_doctor?.full_name || 'Unassigned' }}</strong></div>
              <div>Treatment stage <strong>{{ side.profile.treatment_stage?.replaceAll('_', ' ') || '—' }}</strong></div>
              <div>Treatments <strong>{{ side.treatments }}</strong> · Payments <strong>{{ side.payments }}</strong> · Documents <strong>{{ side.documents }}</strong></div>
            </div>
            <details class="mt-2">
              <summary class="cursor-pointer font-medium">Clinical history and notes</summary>
              <p class="mt-1 whitespace-pre-wrap wrap-anywhere">Medical history · {{ side.profile.medical_history || '—' }}</p>
              <p class="mt-1 whitespace-pre-wrap wrap-anywhere">Dental history · {{ side.profile.dental_history || '—' }}</p>
              <p class="mt-1 whitespace-pre-wrap wrap-anywhere">Notes · {{ side.profile.notes || '—' }}</p>
            </details>
          </section>
        </div>
        <p class="text-sm">The walk-in profile keeps its ID, treatment stage, bite type, and existing details. Missing contact details and doctor assignment come from the portal profile. Treatments, payments, documents, and clinical notes combine under the walk-in profile.</p>
        <label class="flex items-start gap-2 text-sm">
          <input v-model="mergeConfirmed" type="checkbox" class="mt-0.5" :disabled="linking" />
          <span>I verified that both profiles belong to the same patient and reviewed the details above.</span>
        </label>
      </template>
      <p v-if="error" role="alert" class="text-sm text-rose-700">{{ error }}</p>
      <div class="flex flex-wrap justify-end gap-2">
        <Button type="button" label="Cancel" outlined severity="secondary" :disabled="linking" @click="emit('close')" />
        <Button v-if="preview" type="button" label="Merge profiles" :disabled="!mergeConfirmed" :loading="linking" @click="merge" />
        <Button v-else-if="conflict && auth.isAdmin" type="button" label="Review duplicate profiles" :loading="lookingUp" @click="reviewMerge" />
        <Button v-else type="button" label="Link account" :disabled="!candidate || !verified || lookingUp" :loading="linking" @click="link" />
      </div>
    </div>
  </Dialog>
</template>
