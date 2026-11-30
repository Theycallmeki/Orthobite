<script setup lang="ts">
import { computed, ref, useId, watch } from 'vue'
import { isAxiosError } from 'axios'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'
import { appointmentsApi, type AppointmentResponse } from '@/api/appointment'
import { doctorsApi, type DayAvailability, type TimeSlot } from '@/api/doctor'

const props = defineProps<{ appointment: AppointmentResponse }>()
const emit = defineEmits<{ close: []; saved: [appointment: AppointmentResponse] }>()
const dateId = useId()
const timeZone = 'Asia/Manila'
const clinicDate = new Intl.DateTimeFormat('sv-SE', { timeZone, year: 'numeric', month: '2-digit', day: '2-digit' })
const clinicTime = new Intl.DateTimeFormat('en-PH', { timeZone, hour: 'numeric', minute: '2-digit' })
const clinicDay = new Intl.DateTimeFormat('en-PH', { timeZone, dateStyle: 'medium' })
const clinicTimestamp = (value: string) => Date.parse(/(?:Z|[+-]\d{2}:?\d{2})$/i.test(value) ? value : `${value}+08:00`)
const originalStart = clinicTimestamp(props.appointment.start_time)
const today = clinicDate.format()
const originalDate = clinicDate.format(originalStart)
const date = ref(originalDate < today ? today : originalDate)
const month = computed(() => date.value.slice(0, 7))
const days = ref<DayAvailability[]>([])
const selected = ref<TimeSlot | null>(null)
const loading = ref(false)
const availabilityError = ref(false)
const saving = ref(false)
const error = ref('')
let request = 0

const slots = computed(() => days.value.find((day) => day.date === date.value)?.slots.filter((slot) => {
  const start = clinicTimestamp(slot.start_time)
  return slot.is_available && start > Date.now() && start !== originalStart
}) ?? [])

async function loadAvailability() {
  const current = ++request
  days.value = []
  availabilityError.value = false
  if (!month.value) { loading.value = false; return }
  loading.value = true
  try {
    const { data } = await doctorsApi.getDoctorAvailability(props.appointment.doctor_id, month.value)
    if (current === request) days.value = data.days
  } catch {
    if (current === request) availabilityError.value = true
  } finally {
    if (current === request) loading.value = false
  }
}

watch(month, loadAvailability, { immediate: true })
watch(date, () => { selected.value = null; error.value = '' })

async function save() {
  const slot = selected.value
  if (!slot || saving.value) return
  saving.value = true
  error.value = ''
  try {
    const { data } = await appointmentsApi.rescheduleAppointment(props.appointment.id, slot.start_time, slot.end_time)
    emit('saved', data)
  } catch (err) {
    const response = isAxiosError(err) ? err.response : undefined
    const detail = response?.data?.detail
    error.value = typeof detail === 'string' ? detail : 'Could not reschedule the appointment. Try again.'
    if (response?.status === 409 || response?.status === 400) {
      selected.value = null
      void loadAvailability()
    }
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <Dialog :visible="true" modal header="Reschedule appointment" class="w-[min(30rem,calc(100vw-2rem))]"
    :closable="!saving" :close-on-escape="!saving" @update:visible="emit('close')">
    <form class="space-y-4" @submit.prevent="save">
      <div class="text-sm text-slate-600">
        <p>{{ appointment.doctor?.full_name || `Doctor #${appointment.doctor_id}` }}<span v-if="appointment.patient"> · {{ appointment.patient.full_name }}</span></p>
        <p>Current appointment · {{ clinicDay.format(originalStart) }} at {{ clinicTime.format(originalStart) }}</p>
      </div>
      <div>
        <label :for="dateId" class="app-form-label">New appointment date</label>
        <input :id="dateId" v-model="date" type="date" :min="today" :disabled="saving" required
          class="w-full min-w-0 rounded-lg border border-slate-300 px-3 py-2 text-sm" />
      </div>
      <fieldset v-if="date && date >= today" :disabled="saving" class="min-w-0 space-y-2">
        <legend class="text-sm font-medium text-slate-700">Available times (Philippine time)</legend>
        <p v-if="loading" role="status" class="text-sm text-slate-600">Loading available times…</p>
        <p v-else-if="availabilityError" role="alert" class="text-sm text-rose-700">
          Could not load available times. <button type="button" class="underline" @click="loadAvailability">Retry</button>
        </p>
        <p v-else-if="!slots.length" class="text-sm text-slate-600">No open times on this date. Choose another date.</p>
        <div v-else class="grid max-h-48 grid-cols-2 gap-2 overflow-y-auto sm:grid-cols-3">
          <label v-for="slot in slots" :key="slot.start_time" class="flex cursor-pointer items-center gap-2 rounded-lg border border-slate-200 px-2 py-2 text-sm has-checked:border-teal-600 has-checked:bg-teal-50">
            <input v-model="selected" :name="`${dateId}-slot`" type="radio" :value="slot" @change="error = ''" />
            {{ slot.formatted_time }}
          </label>
        </div>
      </fieldset>
      <p v-if="error" role="alert" class="text-sm text-rose-700">{{ error }}</p>
      <div class="flex flex-wrap justify-end gap-2">
        <Button type="button" label="Cancel" outlined severity="secondary" :disabled="saving" @click="emit('close')" />
        <Button type="submit" label="Save new time" :disabled="!selected || loading" :loading="saving" />
      </div>
    </form>
  </Dialog>
</template>
