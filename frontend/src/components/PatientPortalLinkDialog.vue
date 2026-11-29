<script setup lang="ts">
import { ref, useId } from 'vue'
import { isAxiosError } from 'axios'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'
import { patientsApi, type PatientResponse, type PortalAccountCandidate } from '@/api/patient'
import { patientName } from '@/composables/useClinicPatientSelection'

const props = defineProps<{ patient: PatientResponse }>()
const emit = defineEmits<{ close: []; linked: [patient: PatientResponse] }>()
const emailId = useId()
const email = ref('')
const candidate = ref<PortalAccountCandidate | null>(null)
const verified = ref(false)
const lookingUp = ref(false)
const linking = ref(false)
const error = ref('')

function resetCandidate() {
  candidate.value = null
  verified.value = false
  error.value = ''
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
  } finally {
    linking.value = false
  }
}
</script>

<template>
  <Dialog :visible="true" modal header="Link portal account" :closable="!linking" :close-on-escape="!linking"
    class="w-[calc(100%-2rem)] max-w-md" @update:visible="emit('close')">
    <div class="space-y-4">
      <p class="text-sm">Patient profile <strong>{{ patientName(patient) }} · #{{ patient.id }}</strong></p>
      <form class="space-y-2" @submit.prevent="lookup">
        <label :for="emailId" class="app-form-label">Portal account email</label>
        <input :id="emailId" v-model="email" type="email" required :disabled="lookingUp || linking"
          class="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" @input="resetCandidate" />
        <Button type="submit" label="Find account" outlined size="small" :loading="lookingUp" :disabled="linking" />
      </form>
      <div v-if="candidate" class="space-y-3 rounded-lg bg-slate-50 p-3 text-sm">
        <p class="break-all"><strong>{{ candidate.full_name }}</strong><br />{{ candidate.email }}</p>
        <label class="flex items-start gap-2">
          <input v-model="verified" type="checkbox" class="mt-0.5" :disabled="linking" />
          <span>I verified that this portal account belongs to this patient.</span>
        </label>
      </div>
      <p v-if="error" role="alert" class="text-sm text-rose-700">{{ error }}</p>
      <div class="flex flex-wrap justify-end gap-2">
        <Button type="button" label="Cancel" outlined severity="secondary" :disabled="linking" @click="emit('close')" />
        <Button type="button" label="Link account" :disabled="!candidate || !verified" :loading="linking" @click="link" />
      </div>
    </div>
  </Dialog>
</template>
