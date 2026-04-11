{{/*
Expand the name of the chart.
*/}}
{{- define "vision-service.name" -}}
{{- default .Chart.Name .Values.nameOverride | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Create a default fully qualified app name.
*/}}
{{- define "vision-service.fullname" -}}
{{- if .Values.fullnameOverride }}
{{- .Values.fullnameOverride | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- $name := default .Chart.Name .Values.nameOverride }}
{{- if contains $name .Release.Name }}
{{- .Release.Name | trunc 63 | trimSuffix "-" }}
{{- else }}
{{- printf "%s-%s" .Release.Name $name | trunc 63 | trimSuffix "-" }}
{{- end }}
{{- end }}
{{- end }}

{{/*
Create chart name and version as used by the chart label.
*/}}
{{- define "vision-service.chart" -}}
{{- printf "%s-%s" .Chart.Name .Chart.Version | replace "+" "_" | trunc 63 | trimSuffix "-" }}
{{- end }}

{{/*
Common labels
*/}}
{{- define "vision-service.labels" -}}
helm.sh/chart: {{ include "vision-service.chart" . }}
{{ include "vision-service.selectorLabels" . }}
{{- if .Chart.AppVersion }}
app.kubernetes.io/version: {{ .Chart.AppVersion | quote }}
{{- end }}
app.kubernetes.io/managed-by: {{ .Release.Service }}
environment: {{ .Values.env.name }}
{{- end }}

{{/*
Selector labels
*/}}
{{- define "vision-service.selectorLabels" -}}
app.kubernetes.io/name: {{ include "vision-service.name" . }}
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end }}

{{/*
Create the name of the service account to use
*/}}
{{- define "vision-service.serviceAccountName" -}}
{{- if .Values.serviceAccount.create }}
{{- default (include "vision-service.fullname" .) .Values.serviceAccount.name }}
{{- else }}
{{- default "default" .Values.serviceAccount.name }}
{{- end }}
{{- end }}

{{/*
Create the configmap name
*/}}
{{- define "vision-service.configmapName" -}}
{{- include "vision-service.fullname" . }}-config
{{- end }}

{{/*
GCP Secret Manager secret reference
Format: projects/PROJECT_ID/secrets/SECRET_NAME/versions/latest
*/}}
{{- define "vision-service.gcpSecretRef" -}}
{{- $projectId := "hh-product" -}}
projects/{{ $projectId }}/secrets/{{ . }}/versions/latest
{{- end }}
