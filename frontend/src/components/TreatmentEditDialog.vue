<script setup lang="ts">
import { computed, reactive, ref, useId } from 'vue'
import { isAxiosError } from 'axios'
import Button from 'primevue/button'
import Dialog from 'primevue/dialog'
import { recordsApi, type TreatmentRecordResponse, type TreatmentRecordUpdate } from '@/api/record'

const props = defineProps<{ record: TreatmentRecordResponse; patient: string }>()
const emit = defineEmits<{ close: []; saved: [record: TreatmentRecordResponse] }>()
const id = useId()
const draft = reactive({
  name: props.record.treatment_name,
  teeth: props.record.tooth_number ?? '',
  date: props.record.date,
  notes: props.record.notes ?? '',
})
const saving = ref(false)
const error = ref('')

const changes = computed(() => {
  const fields: TreatmentRecordUpdate = {}
  const name = draft.name.trim()
  const teeth = draft.teeth.trim() || null
  const notes = draft.notes.trim() || null
  if (name !== props.record.treatment_name.trim()) fields.treatment_name = name
  if (teeth !== (props.record.tooth_number?.trim() || null)) fields.tooth_number = teeth
  if (draft.date !== props.record.date) fields.date = draft.date
  if (notes !== (props.record.notes?.trim() || null)) fields.notes = notes
  return fields
})
const canSave = computed(() => Boolean(draft.name.trim() && draft.date && Object.keys(changes.value).length))

async function save() {
  if (!canSave.value || saving.value) return
  saving.value = true
  error.value = ''
  try {
    const { data } = await recordsApi.updateTreatmentRecord(props.record.id, changes.value)
    emit('saved', data)
  } catch (err) {
    const detail = isAxiosError(err) ? err.response?.data?.detail : undefined
    error.value = typeof detail === 'string' ? detail : 'Could not update the treatment. Check the details and try again.'
  } finally {
    saving.value = false
  }
}
</script>

<template>
  <Dialog :visible="true" modal header="Edit treatment" class="w-[min(32rem,calc(100vw-2rem))]"
    :closable="!saving" :close-on-escape="!saving" @update:visible="emit('close')">
    <form class="space-y-4" @submit.prevent="save">
      <p class="text-sm text-slate-600">{{ patient }} · Treatment #{{ record.id }}</p>
      <fieldset :disabled="saving" class="grid min-w-0 gap-3 sm:grid-cols-2">
        <div class="sm:col-span-2">
          <label :for="`${id}-name`" class="app-form-label">Procedure name</label>
          <input :id="`${id}-name`" v-model="draft.name" required maxlength="255"
            class="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" />
        </div>
        <div>
          <label :for="`${id}-teeth`" class="app-form-label">Tooth numbers</label>
          <input :id="`${id}-teeth`" v-model="draft.teeth" maxlength="100"
            class="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" />
        </div>
        <div>
          <label :for="`${id}-date`" class="app-form-label">Procedure date</label>
          <input :id="`${id}-date`" v-model="draft.date" type="date" required
            class="w-full min-w-0 rounded-lg border border-slate-300 px-3 py-2 text-sm" />
        </div>
        <div class="sm:col-span-2">
          <label :for="`${id}-notes`" class="app-form-label">Clinical notes</label>
          <textarea :id="`${id}-notes`" v-model="draft.notes" rows="4"
            class="w-full rounded-lg border border-slate-300 px-3 py-2 text-sm" />
        </div>
      </fieldset>
      <p v-if="error" role="alert" class="text-sm text-rose-700">{{ error }}</p>
      <div class="flex flex-wrap justify-end gap-2">
        <Button type="button" label="Cancel" outlined severity="secondary" :disabled="saving" @click="emit('close')" />
        <Button type="submit" label="Save treatment" :loading="saving" :disabled="!canSave" />
      </div>
    </form>
  </Dialog>
</template>
