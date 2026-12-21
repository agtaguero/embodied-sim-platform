{{- define "sim.image" -}}
{{- if not (regexMatch "^[^[:space:]@]+@sha256:[a-f0-9]{64}$" .) -}}
{{- fail "Set control and web images to immutable repository@sha256 digests" -}}
{{- end -}}
{{- . -}}
{{- end -}}

{{- define "sim.workloadNamespace" -}}
{{- default .Release.Namespace .Values.workloadNamespace -}}
{{- end -}}

{{- define "sim.clusterConfiguration" -}}
{{- $config := .Values.clusterConfiguration -}}
{{- if not $config }}
{{- $existing := lookup "v1" "ConfigMap" .Release.Namespace .Values.clusterConfigMap }}
{{- if $existing }}
{{- $config = mustFromJson (required "Existing cluster ConfigMap requires cluster.json" (index $existing.data "cluster.json")) }}
{{- end }}
{{- end }}
{{- mustToJson (default dict $config) -}}
{{- end -}}

{{/* Match the route, then its handler, then a profile offering the handler.
     Retain the normal proxy allowance for preparing inputs and reading results. */}}
{{- define "sim.datasetResponseSeconds" -}}
{{- $config := .config -}}
{{- $routes := default dict $config.routes -}}
{{- $selected := default (index $routes .handler) (index $routes .route) -}}
{{- $seconds := 300 -}}
{{- range $p := $config.profiles -}}
  {{- if and (or (not $selected) (eq $p.id $selected)) (has $.handler (default list $p.handlers)) -}}
    {{- $b := default dict $p.budgets -}}
    {{- $queue := default 0 $b.queue_wait_seconds -}}
    {{- $start := coalesce $b.startup_seconds $config.startup_seconds 300 -}}
    {{- $run := coalesce $b.wall_seconds $p.wall_seconds 3600 -}}
    {{- $stop := coalesce $b.termination_seconds $config.termination_seconds 30 -}}
    {{- $finish := coalesce $b.finalize_seconds $config.finalize_seconds 600 -}}
    {{- $seconds = max $seconds (add 300 $queue $start $run $stop $finish) -}}
  {{- end -}}
{{- end -}}
{{- $seconds -}}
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

{{- define "sim.checkReleaseBindings" -}}
{{- with .Values.releaseImageBindings -}}
{{- $expected := . -}}
{{- $actual := dict -}}
{{- range $role, $ref := $.Values.images -}}
{{- $_ := set $actual (printf "images/%s" $role) $ref -}}
{{- end -}}
{{- range $id, $ref := $.Values.clusterConfiguration.input_staging_images -}}
{{- $_ := set $actual (printf "staging/%s" $id) $ref -}}
{{- end -}}
{{- range $.Values.clusterConfiguration.profiles -}}
{{- $prefix := printf "profile/%s" .id -}}
{{- $_ := set $actual $prefix .image -}}
{{- if kindIs "map" .topology -}}
{{- range $field, $ref := .topology -}}
{{- if hasSuffix "_image" $field -}}
{{- $_ := set $actual (printf "%s/%s" $prefix $field) $ref -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- end -}}
{{- if not (deepEqual $actual $expected) -}}
{{- fail "The control, worker, paired or input-staging image differs from the verified release bindings" -}}
{{- end -}}
{{- end -}}
{{- end -}}
