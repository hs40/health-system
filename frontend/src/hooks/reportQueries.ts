/** 报告与恢复时序 React Query hooks。 */
import { useMemo } from 'react'
import { useQuery, type QueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import type { DailyReport, LoadSeriesResponse, MonthlyReport, WeeklyReport } from '../api/types'
import { loadSeriesKey } from '../lib/loadSeries'
import type { IndexItem } from '../lib/reports'

const REPORT_STALE_MS = 60_000

const reportQuery = <T,>(queryKey: readonly unknown[], url: string) =>
  useQuery<T>({ queryKey, queryFn: () => api.get<T>(url), staleTime: REPORT_STALE_MS, retry: false })

export const useReportIndex = (kind: 'daily' | 'weekly' | 'monthly') =>
  reportQuery<{ kind: string; items: IndexItem[]; count: number }>(
    ['reportIndex', kind],
    `/api/reports/index?kind=${kind}`,
  )

export const useDaily = (date: string) =>
  reportQuery<DailyReport>(['daily', date], `/api/reports/daily?date=${date}`)

export const useWeekly = (weekStart: string) =>
  reportQuery<WeeklyReport>(['weekly', weekStart], `/api/reports/weekly?week_start=${weekStart}`)

export const useMonthly = (month: string) =>
  reportQuery<MonthlyReport>(['monthly', month], `/api/reports/monthly?month=${month}`)

export const useLoadSeries = (from: string, to: string) =>
  reportQuery<LoadSeriesResponse>(loadSeriesKey(from, to), `/api/data/load-series?from=${from}&to=${to}`)

export const usePushEnabled = () =>
  reportQuery<{ enabled: boolean }>(['push-enabled'], '/api/reports/daily/push-enabled')

export type MetricSeriesResp = { metric: string; points: { date: string; value: number }[] }

export function useMetricSeries(metric: string, from: string, to: string, enabled = true) {
  return useQuery<MetricSeriesResp>({
    queryKey: ['series', metric, from, to],
    queryFn: () => api.get(`/api/data/series?metric=${metric}&from=${from}&to=${to}`),
    enabled,
    retry: false,
  })
}

/** 恢复联动指标时序（静息心率 / HRV / 睡眠时长小时 / 可选晨起电量），日报/周报/月报共用。 */
export function useRecoverySeries(
  from: string,
  to: string,
  opts?: { includeBodyBattery?: boolean; sliceLast?: number },
) {
  const rhrQ = useMetricSeries('restingHeartRate', from, to)
  const hrvQ = useMetricSeries('hrvLastNightAvg', from, to)
  const sleepQ = useMetricSeries('sleepDurationSec', from, to)
  const bbQ = useMetricSeries('bodyBatteryMorning', from, to, Boolean(opts?.includeBodyBattery))
  const n = opts?.sliceLast

  const mapPts = (pts?: { date: string; value: number }[]) => {
    const arr = n ? (pts ?? []).slice(-n) : (pts ?? [])
    return arr.map((p) => ({ date: p.date, value: p.value }))
  }

  return {
    rhr: useMemo(() => mapPts(rhrQ.data?.points), [rhrQ.data, n]),
    hrv: useMemo(() => mapPts(hrvQ.data?.points), [hrvQ.data, n]),
    bodyBattery: useMemo(() => mapPts(bbQ.data?.points), [bbQ.data, n]),
    sleep: useMemo(
      () => {
        const pts = sleepQ.data?.points ?? []
        const arr = n ? pts.slice(-n) : pts
        return arr.map((p) => ({
          date: p.date,
          value: p.value !== null ? Math.round((p.value / 3600) * 10) / 10 : null,
        }))
      },
      [sleepQ.data, n],
    ),
  }
}

export function invalidateReport(qc: QueryClient, kind: 'daily' | 'weekly' | 'monthly', key: string): void {
  void qc.invalidateQueries({ queryKey: [kind, key] })
  void qc.invalidateQueries({ queryKey: ['reportIndex', kind] })
}
