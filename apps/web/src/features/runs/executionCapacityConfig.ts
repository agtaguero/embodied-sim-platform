export type CapacityConfiguration = {
  cpu_slots: number | 'auto'
  gpu_devices: Array<number | string> | 'auto'
  gpu_min_free_memory_mib: number
  task_cpu_slots: number
  execution_cpu_slots: number | 'auto'
  memory_mib: number | 'auto'
  ephemeral_storage_mib: number | 'auto'
  task_memory_mib: number | 'auto'
  task_ephemeral_storage_mib: number | 'auto'
  task_gpu_memory_mib: number | 'whole_device'
}
export type CapacityDraft = {
  cpuSlots: string
  gpuDevices: string
  gpuMinFreeMemoryMiB: string
  taskCpuSlots: string
  executionCpuSlots: string
  memoryMiB: string
  ephemeralStorageMiB: string
  taskMemoryMiB: string
  taskEphemeralStorageMiB: string
  taskGpuMemoryMiB: string
}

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
  const memory_mib = draft.memoryMiB === 'auto' ? 'auto' : integer(draft.memoryMiB, 1)
  const ephemeral_storage_mib = draft.ephemeralStorageMiB === 'auto' ? 'auto' : integer(draft.ephemeralStorageMiB, 1)
  const task_memory_mib = draft.taskMemoryMiB === 'auto' ? 'auto' : integer(draft.taskMemoryMiB, 1)
  const task_ephemeral_storage_mib =
    draft.taskEphemeralStorageMiB === 'auto' ? 'auto' : integer(draft.taskEphemeralStorageMiB, 1)
  const task_gpu_memory_mib =
    draft.taskGpuMemoryMiB === 'whole_device' ? 'whole_device' : integer(draft.taskGpuMemoryMiB, 1)
  if (
    memory_mib === null ||
    ephemeral_storage_mib === null ||
    task_memory_mib === null ||
    task_ephemeral_storage_mib === null ||
    task_gpu_memory_mib === null ||
    (memory_mib !== 'auto' && task_memory_mib !== 'auto' && task_memory_mib > memory_mib) ||
    (ephemeral_storage_mib !== 'auto' &&
      task_ephemeral_storage_mib !== 'auto' &&
      task_ephemeral_storage_mib > ephemeral_storage_mib)
  )
    return null
  const memory = {
    memory_mib,
    ephemeral_storage_mib,
    task_memory_mib,
    task_ephemeral_storage_mib,
    task_gpu_memory_mib,
  } as const
  if (
    cpu_slots === null ||
    gpu_min_free_memory_mib === null ||
    task_cpu_slots === null ||
    execution_cpu_slots === null ||
    (cpu_slots !== 'auto' &&
      (task_cpu_slots > cpu_slots || (execution_cpu_slots !== 'auto' && execution_cpu_slots > cpu_slots)))
  )
    return null
  if (draft.gpuDevices === 'auto')
    return { ...memory, cpu_slots, gpu_devices: 'auto', gpu_min_free_memory_mib, task_cpu_slots, execution_cpu_slots }
  const gpu_devices: Array<number | string> = []
  if (draft.gpuDevices.trim()) {
    for (const part of draft.gpuDevices.replaceAll('，', ',').split(',')) {
      const token = part.trim()
      const value = /^GPU-[a-fA-F0-9-]+$/.test(token) ? token : integer(token, 0)
      if (value === null || gpu_devices.includes(value)) return null
      gpu_devices.push(value)
    }
  }
  return { ...memory, cpu_slots, gpu_devices, gpu_min_free_memory_mib, task_cpu_slots, execution_cpu_slots }
}
