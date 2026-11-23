{{- define "sim.image" -}}
{{- if not (regexMatch "^[^[:space:]@]+@sha256:[a-f0-9]{64}$" .) -}}
{{- fail "Set control and web images to immutable repository@sha256 digests" -}}
{{- end -}}
{{- . -}}
{{- end -}}

{{- define "sim.workloadNamespace" -}}
{{- default .Release.Namespace .Values.workloadNamespace -}}
{{- end -}}

{{- define "sim.storageBytes" -}}
{{- $quantity := toString . -}}
{{- $number := regexFind "^[+]?[0-9]+([.][0-9]+)?" $quantity -}}
{{- $unit := trimPrefix $number $quantity -}}
{{- $units := dict "" 1 "m" 0.001 "k" 1000 "K" 1000 "M" 1000000 "G" 1000000000 "T" 1000000000000 "P" 1000000000000000 "E" 1000000000000000000 "Ki" 1024 "Mi" 1048576 "Gi" 1073741824 "Ti" 1099511627776 "Pi" 1125899906842624 "Ei" 1152921504606846976 -}}
{{- if and $number (hasKey $units $unit) -}}
{{- int64 (ceil (mulf (float64 $number) (get $units $unit))) -}}
{{- else if regexMatch "^[+]?[0-9]+([.][0-9]+)?[eE][+-]?[0-9]+$" $quantity -}}
{{- int64 (ceil (float64 $quantity)) -}}
{{- else -}}{{ fail (printf "Unsupported ephemeral storage quantity %q" $quantity) }}{{- end -}}
{{- end -}}

{{- define "sim.workerPeer" -}}
namespaceSelector:
  matchLabels: {kubernetes.io/metadata.name: {{ include "sim.workloadNamespace" . | quote }}}
podSelector:
  matchLabels: {app.kubernetes.io/instance: {{ .Release.Name }}}
  matchExpressions: [{key: execution.sim-platform.io/attempt, operator: Exists}]
{{- end -}}

{{- define "sim.controlPeer" -}}
namespaceSelector:
  matchLabels: {kubernetes.io/metadata.name: {{ .root.Release.Namespace | quote }}}
podSelector:
  matchLabels: {app.kubernetes.io/instance: {{ .root.Release.Name }}, app.kubernetes.io/component: {{ .role }}}
{{- end -}}
