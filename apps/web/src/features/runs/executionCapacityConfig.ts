export type CapacityConfiguration = {
  cpu_slots: number
  gpu_devices: Array<number | string>
  gpu_min_free_memory_mib: number
}
export type CapacityDraft = {cpuSlots: string; gpuDevices: string; gpuMinFreeMemoryMiB: string}

export function parseCapacityDraft(draft: CapacityDraft): CapacityConfiguration | null {
  const integer = (text: string, minimum: number) => {
    if (!/^(0|[1-9][0-9]*)$/.test(text)) return null
    const value = Number(text)
    return Number.isSafeInteger(value) && value >= minimum ? value : null
  }
  const cpu_slots = integer(draft.cpuSlots, 1)
  const gpu_min_free_memory_mib = integer(draft.gpuMinFreeMemoryMiB, 0)
  if (cpu_slots === null || gpu_min_free_memory_mib === null) return null
  const gpu_devices: Array<number | string> = []
  if (draft.gpuDevices.trim()) {
    for (const part of draft.gpuDevices.replaceAll('，', ',').split(',')) {
      const token = part.trim()
      const value = /^GPU-[a-fA-F0-9-]+$/.test(token) ? token : integer(token, 0)
      if (value === null || gpu_devices.includes(value)) return null
      gpu_devices.push(value)
    }
  }
  return {cpu_slots, gpu_devices, gpu_min_free_memory_mib}
}
