export type CapacityConfiguration = {
  cpu_slots: number | 'auto'
  gpu_devices: Array<number | string> | 'auto'
  gpu_min_free_memory_mib: number
  task_cpu_slots: number
  execution_cpu_slots: number | 'auto'
}
export type CapacityDraft = {cpuSlots: string; gpuDevices: string; gpuMinFreeMemoryMiB: string; taskCpuSlots: string; executionCpuSlots: string}

export function parseCapacityDraft(draft: CapacityDraft): CapacityConfiguration | null {
  const integer = (text: string, minimum: number) => {
    if (!/^(0|[1-9][0-9]*)$/.test(text)) return null
    const value = Number(text)
    return Number.isSafeInteger(value) && value >= minimum ? value : null
  }
  const cpu_slots = draft.cpuSlots === 'auto' ? 'auto' : integer(draft.cpuSlots, 1)
  const gpu_min_free_memory_mib = integer(draft.gpuMinFreeMemoryMiB, 0)
  const task_cpu_slots = integer(draft.taskCpuSlots, 1)
  const execution_cpu_slots = draft.executionCpuSlots === 'auto' ? 'auto' : integer(draft.executionCpuSlots, 1)
  if (cpu_slots === null || gpu_min_free_memory_mib === null || task_cpu_slots === null || execution_cpu_slots === null
    || (cpu_slots !== 'auto' && (task_cpu_slots > cpu_slots || (execution_cpu_slots !== 'auto' && execution_cpu_slots > cpu_slots)))) return null
  if (draft.gpuDevices === 'auto') return {cpu_slots, gpu_devices: 'auto', gpu_min_free_memory_mib, task_cpu_slots, execution_cpu_slots}
  const gpu_devices: Array<number | string> = []
  if (draft.gpuDevices.trim()) {
    for (const part of draft.gpuDevices.replaceAll('，', ',').split(',')) {
      const token = part.trim()
      const value = /^GPU-[a-fA-F0-9-]+$/.test(token) ? token : integer(token, 0)
      if (value === null || gpu_devices.includes(value)) return null
      gpu_devices.push(value)
    }
  }
  return {cpu_slots, gpu_devices, gpu_min_free_memory_mib, task_cpu_slots, execution_cpu_slots}
}
