<script setup lang="ts">
import { computed, onMounted, reactive, ref, useId } from 'vue'
import { isAxiosError } from 'axios'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'
import { authApi, type UserResponse } from '@/api/auth'
import { patientsApi, treatmentStages, type PatientProfileDetails, type PatientResponse } from '@/api/patient'
import { patientName } from '@/composables/useClinicPatientSelection'
import { useAuthStore } from '@/stores/auth'

const props = defineProps<{ patient: PatientResponse | null; roster: PatientResponse[] }>()
const emit = defineEmits<{ close: []; saved: [patient: PatientResponse]; select: [id: number] }>()
const auth = useAuthStore()
const id = useId()
const initial = {
  full_name: props.patient?.full_name?.trim() || props.patient?.user?.full_name?.trim() || '',
  date_of_birth: props.patient?.date_of_birth ?? '',
  phone: props.patient?.phone ?? '',
  address: props.patient?.address ?? '',
  emergency_contact_name: props.patient?.emergency_contact_name ?? '',
  emergency_contact_phone: props.patient?.emergency_contact_phone ?? '',
  medical_history: props.patient?.medical_history ?? '',
  dental_history: props.patient?.dental_history ?? '',
  treatment_stage: props.patient?.treatment_stage ?? 'consultation' as const,
  assigned_doctor_id: props.patient?.assigned_doctor_id ?? null,
}
const draft = reactive({ ...initial })
const requiresName = !props.patient || Boolean(initial.full_name)
const canSave = computed(() => !requiresName || Boolean(draft.full_name.trim()))
const contactFields = [
  { key: 'full_name', label: 'Full name', type: 'text', max: 255 },
  { key: 'date_of_birth', label: 'Date of birth', type: 'date' },
  { key: 'phone', label: 'Phone', type: 'tel', max: 50 },
  { key: 'address', label: 'Address', type: 'text', max: 500 },
  { key: 'emergency_contact_name', label: 'Emergency contact name', type: 'text', max: 255 },
  { key: 'emergency_contact_phone', label: 'Emergency contact phone', type: 'tel', max: 50 },
] as const
const saving = ref(false)
const error = ref('')
const doctors = ref<UserResponse[]>([])
const loadingDoctors = ref(false)
const doctorError = ref(false)
const showCurrentDoctor = computed(() => initial.assigned_doctor_id !== null &&
  !doctors.value.some(({ id }) => id === initial.assigned_doctor_id))
const phoneDigits = (phone?: string | null) => (phone ?? '').replace(/\D/g, '').replace(/^(?:63|0)(?=9\d{9}$)/, '')
const normalizedName = (name: string) => name.toLowerCase().trim().replace(/\s+/g, ' ')
const matches = computed(() => {
  if (props.patient) return []
  const name = normalizedName(draft.full_name)
  const phone = phoneDigits(draft.phone)
  return props.roster.filter((patient) =>
    (name.length >= 2 && normalizedName(patientName(patient)).includes(name)) ||
    (phone.length >= 7 && [patient.phone, patient.user?.phone].some((value) => phoneDigits(value).endsWith(phone))),
  )
})

async function loadDoctors() {
  loadingDoctors.value = true
  doctorError.value = false
  try {
    const lists = await Promise.all((['doctor', 'orthodontist'] as const).map(async (role) => {
      const accounts: UserResponse[] = []
      const limit = 100
      for (let skip = 0; ; skip += limit) {
        const { data } = await authApi.listUsers({ role, skip, limit })
        accounts.push(...data)
        if (data.length < limit) return accounts
      }
    }))
    doctors.value = lists.flat().sort((a, b) => a.full_name.localeCompare(b.full_name))
  } catch {
    doctorError.value = true
  } finally {
    loadingDoctors.value = false
  }
}

onMounted(() => { if (auth.isAdmin) void loadDoctors() })

async function save() {
  if (saving.value || !canSave.value) return
  const contact = Object.fromEntries(contactFields.map(({ key }) => [key, draft[key].trim() || null]))
  const payload: PatientProfileDetails = { ...contact }
  if (auth.isDoctor) {
    payload.medical_history = draft.medical_history.trim() || null
    payload.dental_history = draft.dental_history.trim() || null
    payload.treatment_stage = draft.treatment_stage
  }
  if (auth.isAdmin) payload.assigned_doctor_id = draft.assigned_doctor_id

  saving.value = true
  error.value = ''
  try {
    if (props.patient) {
      const changed = Object.fromEntries(Object.entries(payload).filter(([key, value]) => {
        const original = initial[key as keyof typeof initial]
        return value !== (typeof original === 'string' ? original.trim() || null : original)
      }))
      if (Object.keys(changed).length === 0) { emit('close'); return }
      const { data } = await patientsApi.updatePatient(props.patient.id, changed)
      emit('saved', data)
    } else {
      const { data } = await patientsApi.createPatient(payload)
      emit('saved', data)
    }
  } catch (err) {
    const detail = isAxiosError(err) ? err.response?.data?.detail : undefined
    error.value = typeof detail === 'string' ? detail : 'Could not save the patient profile. Try again.'
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <Dialog :visible="true" modal :header="patient ? 'Edit profile' : 'New patient'"
    :closable="!saving" :close-on-escape="!saving" class="w-[calc(100%-2rem)] max-w-xl"
    @update:visible="emit('close')">
    <form class="space-y-4" @submit.prevent="save">
      <p v-if="patient" class="text-sm text-slate-600">{{ patientName(patient) }} · #{{ patient.id }}</p>
      <p v-else class="text-sm text-slate-600">Enter a name or phone number to check for existing profiles.</p>
      <fieldset :disabled="saving" class="grid min-w-0 gap-3 sm:grid-cols-2">
        <div v-for="field in contactFields" :key="field.key" :class="field.key === 'address' ? 'sm:col-span-2' : ''">
          <label :for="`${id}-${field.key}`" class="app-form-label">{{ field.label }}</label>
          <input :id="`${id}-${field.key}`" v-model="draft[field.key]" :type="field.type"
            :maxlength="'max' in field ? field.max : undefined" :required="field.key === 'full_name' && requiresName"
            class="w-full min-w-0 rounded-lg border border-slate-300 bg-white px-3 py-2 text-sm" />
        </div>
      </fieldset>

      <section v-if="matches.length" :aria-labelledby="`${id}-matches`" class="rounded-lg border border-amber-200 bg-amber-50 p-3">
        <h3 :id="`${id}-matches`" class="text-sm font-semibold">Possible existing profiles ({{ matches.length }})</h3>
        <ul class="mt-2 divide-y divide-amber-200">
          <li v-for="match in matches.slice(0, 5)" :key="match.id" class="flex flex-wrap items-center justify-between gap-2 py-2 text-sm">
            <span class="wrap-anywhere">{{ patientName(match) }} · #{{ match.id }}<span v-if="match.phone || match.user?.phone"> · {{ match.phone || match.user?.phone }}</span></span>
            <button type="button" :disabled="saving" class="font-semibold text-teal-800 underline" @click="emit('select', match.id)">Open profile</button>
          </li>
        </ul>
        <p v-if="matches.length > 5" class="text-xs">Enter more of the name or phone to narrow the matches.</p>
      </section>

      <fieldset v-if="auth.isDoctor" :disabled="saving" class="min-w-0 space-y-3 border-t border-slate-200 pt-3">
        <div>
          <label :for="`${id}-stage`" class="app-form-label">Treatment stage</label>
          <select :id="`${id}-stage`" v-model="draft.treatment_stage" class="rounded-lg border border-slate-300 px-3 py-2 text-sm">
            <option v-for="stage in treatmentStages" :key="stage" :value="stage">{{ stage.charAt(0).toUpperCase() + stage.slice(1).replaceAll('_', ' ') }}</option>
          </select>
        </div>
        <div>
          <label :for="`${id}-medical`" class="app-form-label">Medical history</label>
          <textarea :id="`${id}-medical`" v-model="draft.medical_history" rows="3" class="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" />
        </div>
        <div>
          <label :for="`${id}-dental`" class="app-form-label">Dental history</label>
          <textarea :id="`${id}-dental`" v-model="draft.dental_history" rows="3" class="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" />
        </div>
      </fieldset>

      <div v-if="auth.isAdmin" class="border-t border-slate-200 pt-3">
        <label :for="`${id}-doctor`" class="app-form-label">Treating doctor</label>
        <select :id="`${id}-doctor`" v-model="draft.assigned_doctor_id" :disabled="saving || loadingDoctors || doctorError"
          class="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm">
          <option :value="null">Unassigned</option>
          <option v-if="showCurrentDoctor" :value="initial.assigned_doctor_id">{{ patient?.assigned_doctor?.full_name || `Doctor #${initial.assigned_doctor_id}` }}</option>
          <option v-for="doctor in doctors" :key="doctor.id" :value="doctor.id">{{ doctor.full_name }}</option>
        </select>
        <p v-if="loadingDoctors" role="status" class="mt-1 text-xs text-slate-600">Loading doctors…</p>
        <p v-else-if="doctorError" role="alert" class="mt-1 text-sm text-rose-700">
          Could not load doctors. <button type="button" :disabled="saving" class="underline" @click="loadDoctors">Retry</button>
        </p>
      </div>

      <p v-if="error" role="alert" class="text-sm text-rose-700">{{ error }}</p>
      <div class="flex flex-wrap justify-end gap-2">
        <Button type="button" label="Cancel" severity="secondary" outlined :disabled="saving" @click="emit('close')" />
        <Button type="submit" :label="patient ? 'Save profile' : 'Create patient'" :loading="saving" :disabled="!canSave" />
      </div>
    </form>
  </Dialog>
</template>
