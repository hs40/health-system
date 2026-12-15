/** 系统运行参数设置：通用 OpenAI 兼容大模型配置、心率阈值校准与器械档案。 */
import { useEffect, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiError } from '../../api/client'
import type { LlmTestResponse, SystemConfigResponse, SystemConfigUpdateRequest } from '../../api/types'
import { useActionMutation } from '../../hooks/useActionMutation'
import { Section } from '../ui/layout'

const LLM_PRESETS = [
  { provider: 'deepseek', label: 'DeepSeek（默认）', base_url: 'https://api.deepseek.com/v1', model_daily: 'deepseek-chat', model_reasoning: 'deepseek-reasoner' },
  { provider: 'gemini', label: 'Gemini', base_url: 'https://generativelanguage.googleapis.com/v1beta/openai', model_daily: 'gemini-2.5-flash', model_reasoning: 'gemini-2.5-pro' },
  { provider: 'qwen', label: '通义千问', base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1', model_daily: 'qwen-plus', model_reasoning: 'qwq-plus' },
  { provider: 'claude', label: 'Claude（兼容代理）', base_url: 'https://api.anthropic.com/v1', model_daily: 'claude-sonnet-4-20250514', model_reasoning: 'claude-sonnet-4-20250514' },
  { provider: 'custom', label: '自定义 OpenAI 兼容', base_url: '', model_daily: '', model_reasoning: '' },
] as const

const INIT_FORM = {
  provider: 'deepseek', baseUrl: 'https://api.deepseek.com/v1', modelDaily: 'deepseek-chat', modelReasoning: 'deepseek-reasoner',
  apiKeyInput: '', clearKey: false, hrMax: 180, hrRest: 52, age: 40, sex: 'male', equipmentTier: 'tier1_home',
  hasPullupBar: true, pullupStage: 1, pullupHangSec: 25, lthrBpm: '', ltPaceSec: '',
  dumbbellInput: '2.5 / 3 / 4 / 5.5 / 6.5 / 7 / 8 / 9.5', dumbbellPair: true,
}

const INPUT_CLS = 'mt-1 w-full rounded border hs-bd hs-bg px-2.5 py-1.5 text-sm hs-text'
const SMALL_CLS = 'rounded border hs-bd hs-bg px-2 py-1 text-xs hs-text'

export function SystemConfigSection() {
  const qc = useQueryClient()
  const cfg = useQuery<SystemConfigResponse, ApiError>({ queryKey: ['opsConfig'], queryFn: () => api.get('/api/ops/config') })
  const [f, setF] = useState(INIT_FORM)
  const [notice, setNotice] = useState<string | null>(null)
  const [testNotice, setTestNotice] = useState<{ ok: boolean; text: string } | null>(null)
  const patch = <K extends keyof typeof INIT_FORM>(k: K, v: (typeof INIT_FORM)[K]) => setF((prev) => ({ ...prev, [k]: v }))

  useEffect(() => {
    const d = cfg.data
    if (!d) return
    setF((prev) => ({
      ...prev,
      provider: d.llm.provider, baseUrl: d.llm.base_url, modelDaily: d.llm.model_daily, modelReasoning: d.llm.model_reasoning,
      hrMax: d.hr_max_bpm, hrRest: d.hr_rest_bpm, age: d.age ?? 40, sex: d.sex ?? 'male',
      equipmentTier: d.equipment_tier ?? 'tier1_home', hasPullupBar: d.has_pullup_bar ?? true,
      pullupStage: d.pullup_stage ?? 1, pullupHangSec: d.pullup_hang_sec ?? 25,
      lthrBpm: d.lthr_bpm != null ? String(d.lthr_bpm) : '', ltPaceSec: d.lt_pace_sec_per_km != null ? String(d.lt_pace_sec_per_km) : '',
      dumbbellInput: d.dumbbell_weights_kg?.length ? d.dumbbell_weights_kg.join(' / ') : prev.dumbbellInput,
      dumbbellPair: Boolean(d.dumbbell_is_pair), apiKeyInput: '', clearKey: false,
    }))
  }, [cfg.data])

  const save = useActionMutation<SystemConfigResponse>({
    mutationFn: () => {
      const weights = f.dumbbellInput.split(/[,，/\s]+/).map((s) => Number(s.trim())).filter((n) => Number.isFinite(n) && n >= 0.5 && n <= 100)
      const payload: SystemConfigUpdateRequest = {
        llm: { provider: f.provider, base_url: f.baseUrl.trim(), model_daily: f.modelDaily.trim(), model_reasoning: f.modelReasoning.trim(), api_key: f.apiKeyInput.trim() || null, clear_api_key: f.clearKey },
        hr_max_bpm: Number(f.hrMax) || 180, hr_rest_bpm: Number(f.hrRest) || 52,
        dumbbell_weights_kg: weights.length ? weights : undefined, dumbbell_is_pair: f.dumbbellPair,
        age: Number(f.age) || 40, sex: f.sex, equipment_tier: f.equipmentTier, has_pullup_bar: f.hasPullupBar,
        pullup_stage: Number(f.pullupStage) || 1, pullup_hang_sec: Number(f.pullupHangSec) || 0,
        lthr_bpm: f.lthrBpm.trim() ? Number(f.lthrBpm) : null, lt_pace_sec_per_km: f.ltPaceSec.trim() ? Number(f.ltPaceSec) : null,
      }
      return api.put('/api/ops/config', payload)
    },
    setStatus: (m) => setNotice(m), successMsg: '运行配置已保存并即时生效（加密密钥已脱敏保存）',
    errorPrefix: '保存失败', invalidate: [['health'], ['opsConfig']],
    onSuccess: (res) => { qc.setQueryData(['opsConfig'], res); setF((prev) => ({ ...prev, apiKeyInput: '', clearKey: false })) },
  })

  const testLlm = useActionMutation<LlmTestResponse>({
    mutationFn: () => api.post('/api/ops/config/test-llm', { model: f.modelDaily.trim() || null }),
    onSuccess: (res) =>
      setTestNotice({
        ok: res.ok,
        text: res.ok
          ? `连通成功：${res.provider} / ${res.model}（耗时 ${res.latency_ms} ms，返回键 ${res.reply_keys?.join(', ') || 'ok'}）`
          : `连通失败（${res.provider} / ${res.model}）：${res.error ?? '未知错误'}`,
      }),
    onError: (e) => setTestNotice({ ok: false, text: `测试请求失败：[${e.code}] ${e.message}` }),
  })

  const d = cfg.data
  const llmDirty = Boolean(
    d && (
      f.provider !== d.llm.provider
      || f.baseUrl.trim() !== d.llm.base_url
      || f.modelDaily.trim() !== d.llm.model_daily
      || f.modelReasoning.trim() !== d.llm.model_reasoning
      || f.apiKeyInput.trim() !== ''
      || f.clearKey
    ),
  )
  const llmFields = d ? ([
    ['baseUrl', 'API Base URL（OpenAI 兼容）', 'https://api.deepseek.com/v1', 'text'],
    ['apiKeyInput', `API Key（${d.llm.has_api_key ? `已配置 ${d.llm.api_key_masked ?? '***'}` : '未配置'}）`, d.llm.has_api_key ? '留空保持现有密钥不变' : '输入 API Key', 'password'],
    ['modelDaily', '日常快速模型（日报 / 每日调课）', 'deepseek-chat', 'text'],
    ['modelReasoning', '深度推理模型（能力回溯 / 12 周规划）', 'deepseek-reasoner', 'text'],
  ] as const) : []

  return (
    <Section id="ops-config" title="模型与数据源配置" hint="本地群晖库为教练唯一数据源；支持热切换兼容 OpenAI 协议大模型与心率/器械档案">
      {cfg.isLoading && <div className="hs-skeleton h-28" />}
      {cfg.error && <p className="text-sm hs-text-p1">读取配置失败：[{(cfg.error as ApiError).code}] {(cfg.error as ApiError).message}</p>}
      {d && (
        <div className="space-y-4">
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-xs font-semibold hs-text-3">通用大模型预设：</span>
              {LLM_PRESETS.map((p) => {
                const active = f.provider === p.provider
                return (
                  <button
                    key={p.provider}
                    type="button"
                    onClick={() => setF((prev) => ({ ...prev, provider: p.provider, baseUrl: p.base_url || prev.baseUrl, modelDaily: p.model_daily || prev.modelDaily, modelReasoning: p.model_reasoning || prev.modelReasoning }))}
                    className="rounded border px-2 py-0.5 text-xs transition"
                    style={{ borderColor: active ? 'var(--hs-accent)' : 'var(--hs-border)', background: active ? 'var(--hs-accent-soft)' : 'var(--hs-surface)', color: active ? 'var(--hs-accent-ink)' : 'var(--hs-ink-2)', fontWeight: active ? 700 : 500 }}
                  >
                    {p.label}
                  </button>
                )
              })}
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              {llmFields.map(([k, label, placeholder, type]) => (
                <label key={k} className="block text-xs hs-text-3">
                  {label}
                  <input type={type} className={INPUT_CLS} value={f[k]} onChange={(e) => patch(k, e.target.value)} placeholder={placeholder} />
                </label>
              ))}
            </div>
            {d.llm.has_api_key && (
              <label className="inline-flex items-center gap-2 text-xs hs-text-3">
                <input type="checkbox" checked={f.clearKey} onChange={(e) => patch('clearKey', e.target.checked)} />
                保存时清空覆盖密钥（回退为 .env 默认配置）
              </label>
            )}
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            {([['hrMax', '最大心率 HR_max（bpm）', 140, 220], ['hrRest', '静息基线参考 RHR（bpm）', 30, 95]] as const).map(([k, label, min, max]) => (
              <label key={k} className="block text-xs hs-text-3">
                {label}
                <input type="number" min={min} max={max} className={INPUT_CLS} value={f[k]} onChange={(e) => patch(k, Number(e.target.value))} />
              </label>
            ))}
          </div>

          {d.hr_zones && d.hr_zones.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5 text-xs hs-text-3">
              <span>当前 Karvonen 区间：</span>
              {d.hr_zones.map((z) => <span key={z.name} className="rounded border hs-bd hs-bg-2 px-1.5 py-0.5">{z.name} {z.low_bpm}–{z.high_bpm}</span>)}
            </div>
          )}

          <div className="rounded-lg border hs-bd hs-bg-2 p-3 space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <label className="block flex-1 min-w-[220px] text-xs hs-text-3">
                家用可调哑铃单只档位（kg，用 / 或逗号分隔）
                <input className={INPUT_CLS} value={f.dumbbellInput} onChange={(e) => patch('dumbbellInput', e.target.value)} placeholder="2.5 / 3 / 4 / 5.5 / 6.5 / 7 / 8 / 9.5" />
              </label>
              <label className="inline-flex items-center gap-2 text-xs hs-text-2 pt-4">
                <input type="checkbox" checked={f.dumbbellPair} onChange={(e) => patch('dumbbellPair', e.target.checked)} />成对可调（双只）
              </label>
            </div>
            <p className="text-[11px] hs-text-3">当前生效档位（{d.dumbbell_is_pair ? '成对·单只' : '单只'}）：{(d.dumbbell_weights_kg ?? []).join(' / ')} kg</p>
            <div className="grid gap-3 pt-2 sm:grid-cols-4">
              <label className="block text-xs hs-text-3">
                年龄 / 性别
                <div className="mt-1 flex gap-1.5">
                  <input type="number" min={16} max={90} className={`w-16 ${SMALL_CLS}`} value={f.age} onChange={(e) => patch('age', Number(e.target.value))} />
                  <select className={`flex-1 ${SMALL_CLS}`} value={f.sex} onChange={(e) => patch('sex', e.target.value)}>
                    <option value="male">男</option><option value="female">女</option>
                  </select>
                </div>
              </label>
              <label className="block text-xs hs-text-3">
                器材分级
                <select className={`mt-1 w-full ${SMALL_CLS}`} value={f.equipmentTier} onChange={(e) => patch('equipmentTier', e.target.value)}>
                  <option value="tier1_home">Tier 1 居家徒手+哑铃</option>
                  <option value="tier2_home_rack">Tier 2 居家龙门架</option>
                  <option value="tier3_gym">Tier 3 商业健身房</option>
                </select>
              </label>
              <label className="block text-xs hs-text-3">
                引体四阶 / 悬吊(s)
                <div className="mt-1 flex items-center gap-1.5">
                  <input type="checkbox" checked={f.hasPullupBar} onChange={(e) => patch('hasPullupBar', e.target.checked)} title="单杠" />
                  <select className="flex-1 rounded border hs-bd hs-bg px-1.5 py-1 text-xs hs-text" value={f.pullupStage} onChange={(e) => patch('pullupStage', Number(e.target.value))}>
                    <option value={1}>S1 悬吊</option><option value={2}>S2 离心</option><option value={3}>S3 助力</option><option value={4}>S4 严格</option>
                  </select>
                  <input type="number" min={0} max={300} className="w-14 rounded border hs-bd hs-bg px-1.5 py-1 text-xs hs-text" value={f.pullupHangSec} onChange={(e) => patch('pullupHangSec', Number(e.target.value))} />
                </div>
              </label>
              <label className="block text-xs hs-text-3">
                LTHR / 阈配速(s/km)
                <div className="mt-1 flex gap-1.5">
                  <input type="number" placeholder="LTHR" className={`w-1/2 ${SMALL_CLS}`} value={f.lthrBpm} onChange={(e) => patch('lthrBpm', e.target.value)} />
                  <input type="number" placeholder="配速s" className={`w-1/2 ${SMALL_CLS}`} value={f.ltPaceSec} onChange={(e) => patch('ltPaceSec', e.target.value)} />
                </div>
              </label>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button className="hs-btn hs-btn-primary" onClick={() => save.mutate()} disabled={save.isPending || testLlm.isPending}>{save.isPending ? '保存中…' : '保存运行配置'}</button>
            <button
              className="hs-btn"
              onClick={() => testLlm.mutate()}
              disabled={save.isPending || testLlm.isPending || llmDirty}
              title={llmDirty ? '大模型配置有未保存修改，请先保存后再测试连通性' : '测试当前已保存的大模型连通性'}
            >
              {testLlm.isPending ? '测试中…' : '测试当前模型连通性'}
            </button>
            {llmDirty && <span className="text-xs" style={{ color: 'var(--hs-p2)' }}>大模型参数已修改，请先保存后再测试</span>}
          </div>
          {notice && <p className="text-xs hs-text-2">{notice}</p>}
          {testNotice && <p className={`text-xs ${testNotice.ok ? 'hs-text-2' : 'hs-text-p1'}`}>{testNotice.text}</p>}
        </div>
      )}
    </Section>
  )
}
