{{- define "sim.image" -}}
{{- if not (regexMatch "^[^[:space:]@]+@sha256:[a-f0-9]{64}$" .) -}}
{{- fail "Set control and web images to immutable repository@sha256 digests" -}}
{{- end -}}
{{- . -}}
{{- end -}}
