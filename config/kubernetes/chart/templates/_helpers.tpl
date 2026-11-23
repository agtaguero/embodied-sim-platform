{{- define "sim.image" -}}
{{- if not (regexMatch "^[^[:space:]@]+@sha256:[a-f0-9]{64}$" .) -}}
{{- fail "Set control and web images to immutable repository@sha256 digests" -}}
{{- end -}}
{{- . -}}
{{- end -}}

{{- define "sim.workloadNamespace" -}}
{{- default .Release.Namespace .Values.workloadNamespace -}}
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
