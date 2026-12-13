/** 前端类型：由后端 OpenAPI 契约（`./schema`）派生；未注册为独立 component 的类型在此手写。 */
import type { components } from './schema'

type S = components['schemas']

export type PriorityLevel = S['PriorityLevel']
export type DataState = S['DataState']
export type QualityGrade = S['QualityGrade']
export type TaskStatus = 'success' | 'partial' | 'failed' | 'retry' | 'unknown'

export type DepStatus = S['DepStatus']
export type HealthResponse = S['HealthResponse']
export type SyncStatusResponse = S['SyncStatusResponse']
export type TaskRun = S['TaskRun']
export type AuditEvent = S['AuditEvent']
export type RiskAssessment = S['RiskAssessment']
export type DataQualityReport = S['DataQualityReport']
export type DailyReport = S['DailyReport']
export type WeeklyReport = S['WeeklyReport']
export type WeeklyPlan = S['WeeklyPlan']
export type PlanConflict = S['PlanConflict']
export type PlanEvaluation = S['PlanEvaluation']
export type UploadResult = S['UploadResult']
export type RawDailyRef = S['RawDailyRef']
export type StandardDetail = S['StandardDetail']
export type Baseline = S['Baseline']
export type MonthlyReport = S['MonthlyReport']
export type Plan12Week = S['Plan12Week']
export type StrategyVersion = S['StrategyVersion']
export type StrategyEvent = S['StrategyEvent']
export type StrategyDiff = S['StrategyDiff']
export type FaultRecoveryTask = S['FaultRecoveryTask']
export type Message = S['Message']
export type MessageListResponse = S['MessageListResponse']
export type StrategyStatus = S['StrategyStatus']
export type FaultSeverity = S['FaultSeverity']
export type MessageCategory = S['MessageCategory']
export type MessageImportance = S['MessageImportance']
export type SeriesResponse = S['SeriesResponse']
export type LoadSeriesResponse = S['LoadSeriesResponse']
export type LoadSeriesDay = S['LoadSeriesDay']
export type HrParamsView = S['HrParamsView']
export type EnvironmentResponse = S['EnvironmentResponse']
export type Plan12WeekItem = S['Plan12WeekItem']
export type Plan12WeekGenerateRequest = S['Plan12WeekGenerateRequest']
export type Plan12WeekScheduleUpdateRequest = S['Plan12WeekScheduleUpdateRequest']
export type WeekPlanDay = S['WeekPlanDay']
export type WeekPlanCard = S['WeekPlanCard']
export type TrainingSession = S['TrainingSession']
export type StrengthSet = S['StrengthSet']
export type AthleteProfileResponse = S['AthleteProfileResponse']
export type DailyProposalResponse = S['DailyProposalResponse']
export type DailyProposalConfirmRequest = S['DailyProposalConfirmRequest']
export type DailyProposalConfirmResponse = S['DailyProposalConfirmResponse']
export type WeeklySyncGarminItem = S['WeeklySyncGarminItem']
export type WeeklySyncGarminResponse = S['WeeklySyncGarminResponse']
export type SystemConfigResponse = S['SystemConfigResponse']
export type SystemConfigUpdateRequest = S['SystemConfigUpdateRequest']
export type LlmTestResponse = S['LlmTestResponse']
export type BenchmarkCreateRequest = S['BenchmarkCreateRequest']
export type BenchmarkItemResponse = S['BenchmarkItemResponse']
export type BenchmarkListResponse = S['BenchmarkListResponse']
export type BenchmarkScheduleTestRequest = S['BenchmarkScheduleTestRequest']
export type BenchmarkScheduleTestResponse = S['BenchmarkScheduleTestResponse']

export interface StrategyChange {
  event_id: string
  event_type: string
  changed_at: string
  version_number?: string | null
  change_type?: string | null
  reason?: string | null
  effective_at?: string | null
  [k: string]: unknown
}
export interface FieldDiff { field: string; before: unknown; after: unknown }
export interface StrategyLink { version_number: string; created_at: string }
