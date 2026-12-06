/**
 * 系统运行参数设置：通用 OpenAI 兼容大模型配置、Tredict 旁路开关、心率阈值校准。
 */
import { useEffect, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, ApiError } from '../../api/client'
import type {
  LlmTestResponse,
  SystemConfigResponse,
  SystemConfigUpdateRequest,
} from '../../api/types'
import { Chip } from '../ui/badges'
import { Section } from '../ui/layout'

const LLM_PRESETS = [
  {
    provider: 'deepseek',
    label: 'DeepSeek（默认）',
    base_url: 'https://api.deepseek.com/v1',
    model_daily: 'deepseek-chat',
    model_reasoning: 'deepseek-reasoner',
  },
  {
    provider: 'gemini',
    label: 'Gemini',
    base_url: 'https://generativelanguage.googleapis.com/v1beta/openai',
    model_daily: 'gemini-2.5-flash',
    model_reasoning: 'gemini-2.5-pro',
  },
  {
    provider: 'qwen',
    label: '通义千问',
    base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    model_daily: 'qwen-plus',
    model_reasoning: 'qwq-plus',
  },
  {
    provider: 'claude',
    label: 'Claude（兼容代理）',
    base_url: 'https://api.anthropic.com/v1',
    model_daily: 'claude-sonnet-4-20250514',
    model_reasoning: 'claude-sonnet-4-20250514',
  },
  {
    provider: 'custom',
    label: '自定义 OpenAI 兼容',
    base_url: '',
    model_daily: '',
    model_reasoning: '',
  },
] as const

export function SystemConfigSection() {
  const qc = useQueryClient()
  const cfg = useQuery<SystemConfigResponse, ApiError>({
    queryKey: ['opsConfig'],
    queryFn: () => api.get<SystemConfigResponse>('/api/ops/config'),
  })

  const [provider, setProvider] = useState('deepseek')
  const [baseUrl, setBaseUrl] = useState('https://api.deepseek.com/v1')
  const [modelDaily, setModelDaily] = useState('deepseek-chat')
  const [modelReasoning, setModelReasoning] = useState('deepseek-reasoner')
  const [apiKeyInput, setApiKeyInput] = useState('')
  const [clearKey, setClearKey] = useState(false)
  const [tredictEnabled, setTredictEnabled] = useState(false)
  const [hrMax, setHrMax] = useState(180)
  const [hrRest, setHrRest] = useState(52)
  const [age, setAge] = useState(40)
  const [sex, setSex] = useState('male')
  const [equipmentTier, setEquipmentTier] = useState('tier1_home')
  const [hasPullupBar, setHasPullupBar] = useState(true)
  const [pullupStage, setPullupStage] = useState(1)
  const [pullupHangSec, setPullupHangSec] = useState(25)
  const [lthrBpm, setLthrBpm] = useState('')
  const [ltPaceSec, setLtPaceSec] = useState('')
  const [dumbbellInput, setDumbbellInput] = useState('2.5 / 3 / 4 / 5.5 / 6.5 / 7 / 8 / 9.5')
  const [dumbbellPair, setDumbbellPair] = useState(true)
  const [notice, setNotice] = useState<string | null>(null)
  const [testNotice, setTestNotice] = useState<{ ok: boolean; text: string } | null>(null)

  useEffect(() => {
    const d = cfg.data
    if (!d) return
    setProvider(d.llm.provider)
    setBaseUrl(d.llm.base_url)
    setModelDaily(d.llm.model_daily)
    setModelReasoning(d.llm.model_reasoning)
    setTredictEnabled(d.tredict_sync_enabled)
    setHrMax(d.hr_max_bpm)
    setHrRest(d.hr_rest_bpm)
    setAge(d.age ?? 40)
    setSex(d.sex ?? 'male')
    setEquipmentTier(d.equipment_tier ?? 'tier1_home')
    setHasPullupBar(d.has_pullup_bar ?? true)
    setPullupStage(d.pullup_stage ?? 1)
    setPullupHangSec(d.pullup_hang_sec ?? 25)
    setLthrBpm(d.lthr_bpm != null ? String(d.lthr_bpm) : '')
    setLtPaceSec(d.lt_pace_sec_per_km != null ? String(d.lt_pace_sec_per_km) : '')
    if (d.dumbbell_weights_kg && d.dumbbell_weights_kg.length > 0) {
      setDumbbellInput(d.dumbbell_weights_kg.join(' / '))
    }
    setDumbbellPair(Boolean(d.dumbbell_is_pair))
    setApiKeyInput('')
    setClearKey(false)
  }, [cfg.data])

  const save = useMutation<SystemConfigResponse, ApiError>({
    mutationFn: () => {
      const parsedWeights = dumbbellInput
        .split(/[,，/\s]+/)
        .map((s) => Number(s.trim()))
        .filter((n) => Number.isFinite(n) && n >= 0.5 && n <= 100)
      const payload: SystemConfigUpdateRequest = {
        llm: {
          provider,
          base_url: baseUrl.trim(),
          model_daily: modelDaily.trim(),
          model_reasoning: modelReasoning.trim(),
          api_key: apiKeyInput.trim() || null,
          clear_api_key: clearKey,
        },
        tredict_sync_enabled: tredictEnabled,
        hr_max_bpm: Number(hrMax) || 180,
        hr_rest_bpm: Number(hrRest) || 52,
        dumbbell_weights_kg: parsedWeights.length > 0 ? parsedWeights : undefined,
        dumbbell_is_pair: dumbbellPair,
        age: Number(age) || 40,
        sex,
        equipment_tier: equipmentTier,
        has_pullup_bar: hasPullupBar,
        pullup_stage: Number(pullupStage) || 1,
        pullup_hang_sec: Number(pullupHangSec) || 0,
        lthr_bpm: lthrBpm.trim() ? Number(lthrBpm) : null,
        lt_pace_sec_per_km: ltPaceSec.trim() ? Number(ltPaceSec) : null,
      }
      return api.put<SystemConfigResponse>('/api/ops/config', payload)
    },
    onSuccess: (res) => {
      qc.setQueryData(['opsConfig'], res)
      setApiKeyInput('')
      setClearKey(false)
      setNotice('运行配置已保存并即时生效（加密密钥已脱敏保存）')
      void qc.invalidateQueries({ queryKey: ['health'] })
      void qc.invalidateQueries({ queryKey: ['opsConfig'] })
    },
    onError: (e) => setNotice(`保存失败：[${e.code}] ${e.message}`),
  })

  const testLlm = useMutation<LlmTestResponse, ApiError>({
    mutationFn: () =>
      api.post<LlmTestResponse>('/api/ops/config/test-llm', {
        model: modelDaily.trim() || null,
      }),
    onSuccess: (res) => {
      setTestNotice({
        ok: res.ok,
        text: res.ok
          ? `连通成功：${res.provider} / ${res.model}（耗时 ${res.latency_ms} ms，返回键 ${res.reply_keys?.join(', ') || 'ok'}）`
          : `连通失败（${res.provider} / ${res.model}）：${res.error ?? '未知错误'}`,
      })
    },
    onError: (e) => setTestNotice({ ok: false, text: `测试请求失败：[${e.code}] ${e.message}` }),
  })

  const d = cfg.data

  return (
    <Section
      id="ops-config"
      title="模型与数据源配置"
      hint="本地群晖库为教练唯一数据源；支持热切换兼容 OpenAI 协议大模型与 Tredict 旁路同步开关"
    >
      {cfg.isLoading && <div className="hs-skeleton h-28" />}
      {cfg.error && (
        <p className="text-sm hs-text-p1">
          读取配置失败：[{(cfg.error as ApiError).code}] {(cfg.error as ApiError).message}
        </p>
      )}

      {d && (
        <div className="space-y-4">
          {/* 1. LLM 预设切换 */}
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="text-xs font-semibold hs-text-3">通用大模型预设：</span>
              {LLM_PRESETS.map((p) => {
                const active = provider === p.provider
                return (
                  <button
                    key={p.provider}
                    type="button"
                    onClick={() => {
                      setProvider(p.provider)
                      if (p.base_url) setBaseUrl(p.base_url)
                      if (p.model_daily) setModelDaily(p.model_daily)
                      if (p.model_reasoning) setModelReasoning(p.model_reasoning)
                    }}
                    className="rounded border px-2 py-0.5 text-xs transition"
                    style={{
                      borderColor: active ? 'var(--hs-accent)' : 'var(--hs-border)',
                      background: active ? 'var(--hs-accent-soft)' : 'var(--hs-surface)',
                      color: active ? 'var(--hs-accent-ink)' : 'var(--hs-ink-2)',
                      fontWeight: active ? 700 : 500,
                    }}
                  >
                    {p.label}
                  </button>
                )
              })}
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <label className="block text-xs hs-text-3">
                API Base URL（OpenAI 兼容）
                <input
                  className="mt-1 w-full rounded border hs-bd hs-bg px-2.5 py-1.5 text-sm hs-text"
                  value={baseUrl}
                  onChange={(e) => setBaseUrl(e.target.value)}
                  placeholder="https://api.deepseek.com/v1"
                />
              </label>
              <label className="block text-xs hs-text-3">
                API Key（{d.llm.has_api_key ? `已配置 ${d.llm.api_key_masked ?? '***'}` : '未配置'}）
                <input
                  type="password"
                  className="mt-1 w-full rounded border hs-bd hs-bg px-2.5 py-1.5 text-sm hs-text"
                  value={apiKeyInput}
                  onChange={(e) => setApiKeyInput(e.target.value)}
                  placeholder={d.llm.has_api_key ? '留空保持现有密钥不变' : '输入 API Key'}
                />
              </label>
              <label className="block text-xs hs-text-3">
                日常快速模型（日报 / 每日调课）
                <input
                  className="mt-1 w-full rounded border hs-bd hs-bg px-2.5 py-1.5 text-sm hs-text"
                  value={modelDaily}
                  onChange={(e) => setModelDaily(e.target.value)}
                  placeholder="deepseek-chat"
                />
              </label>
              <label className="block text-xs hs-text-3">
                深度推理模型（能力回溯 / 12 周规划）
                <input
                  className="mt-1 w-full rounded border hs-bd hs-bg px-2.5 py-1.5 text-sm hs-text"
                  value={modelReasoning}
                  onChange={(e) => setModelReasoning(e.target.value)}
                  placeholder="deepseek-reasoner"
                />
              </label>
            </div>

            {d.llm.has_api_key && (
              <label className="inline-flex items-center gap-2 text-xs hs-text-3">
                <input
                  type="checkbox"
                  checked={clearKey}
                  onChange={(e) => setClearKey(e.target.checked)}
                />
                保存时清空覆盖密钥（回退为 .env 默认配置）
              </label>
            )}
          </div>

          {/* 2. 数据源与Tredict旁路开关 */}
          <div className="rounded-lg border hs-bd hs-bg-2 p-3 space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <label className="inline-flex items-center gap-2 text-sm font-medium hs-text">
                <input
                  type="checkbox"
                  checked={tredictEnabled}
                  onChange={(e) => setTredictEnabled(e.target.checked)}
                />
                启用 Tredict 云端旁路同步（可选）
              </label>
              <Chip tone={tredictEnabled ? 'p3' : 'neutral'}>
                {tredictEnabled ? '旁路已开启' : '纯本地模式（旁路关闭）'}
              </Chip>
            </div>
            <p className="text-xs hs-text-3">
              教练引擎、12 周滚动规划与每日调课均只读取本地群晖数据库，不依赖 Tredict；确认周计划后按需同步至 Garmin 训练库（不自动排入手表日历）。
            </p>
          </div>

          {/* 3. 心率校准与器械档案 */}
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="block text-xs hs-text-3">
              最大心率 HR_max（bpm）
              <input
                type="number"
                min={140}
                max={220}
                className="mt-1 w-full rounded border hs-bd hs-bg px-2.5 py-1.5 text-sm hs-text"
                value={hrMax}
                onChange={(e) => setHrMax(Number(e.target.value))}
              />
            </label>
            <label className="block text-xs hs-text-3">
              静息基线参考 RHR（bpm）
              <input
                type="number"
                min={30}
                max={95}
                className="mt-1 w-full rounded border hs-bd hs-bg px-2.5 py-1.5 text-sm hs-text"
                value={hrRest}
                onChange={(e) => setHrRest(Number(e.target.value))}
              />
            </label>
          </div>

          {d.hr_zones && d.hr_zones.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5 text-xs hs-text-3">
              <span>当前 Karvonen 区间：</span>
              {d.hr_zones.map((z) => (
                <span key={z.name} className="rounded border hs-bd hs-bg-2 px-1.5 py-0.5">
                  {z.name} {z.low_bpm}–{z.high_bpm}
                </span>
              ))}
            </div>
          )}

          <div className="rounded-lg border hs-bd hs-bg-2 p-3 space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <label className="block flex-1 min-w-[220px] text-xs hs-text-3">
                家用可调哑铃单只档位（kg，用 / 或逗号分隔）
                <input
                  className="mt-1 w-full rounded border hs-bd hs-bg px-2.5 py-1.5 text-sm hs-text"
                  value={dumbbellInput}
                  onChange={(e) => setDumbbellInput(e.target.value)}
                  placeholder="2.5 / 3 / 4 / 5.5 / 6.5 / 7 / 8 / 9.5"
                />
              </label>
              <label className="inline-flex items-center gap-2 text-xs hs-text-2 pt-4">
                <input
                  type="checkbox"
                  checked={dumbbellPair}
                  onChange={(e) => setDumbbellPair(e.target.checked)}
                />
                成对可调（双只）
              </label>
            </div>
            <p className="text-[11px] hs-text-3">
              当前生效档位（{d.dumbbell_is_pair ? '成对·单只' : '单只'}）：
              {(d.dumbbell_weights_kg ?? []).join(' / ')} kg
            </p>
            <div className="grid gap-3 pt-2 sm:grid-cols-4">
              <label className="block text-xs hs-text-3">
                年龄 / 性别
                <div className="mt-1 flex gap-1.5">
                  <input
                    type="number"
                    min={16}
                    max={90}
                    className="w-16 rounded border hs-bd hs-bg px-2 py-1 text-xs hs-text"
                    value={age}
                    onChange={(e) => setAge(Number(e.target.value))}
                  />
                  <select
                    className="flex-1 rounded border hs-bd hs-bg px-2 py-1 text-xs hs-text"
                    value={sex}
                    onChange={(e) => setSex(e.target.value)}
                  >
                    <option value="male">男</option>
                    <option value="female">女</option>
                  </select>
                </div>
              </label>
              <label className="block text-xs hs-text-3">
                器材分级
                <select
                  className="mt-1 w-full rounded border hs-bd hs-bg px-2 py-1 text-xs hs-text"
                  value={equipmentTier}
                  onChange={(e) => setEquipmentTier(e.target.value)}
                >
                  <option value="tier1_home">Tier 1 居家徒手+哑铃</option>
                  <option value="tier2_home_rack">Tier 2 居家龙门架</option>
                  <option value="tier3_gym">Tier 3 商业健身房</option>
                </select>
              </label>
              <label className="block text-xs hs-text-3">
                引体四阶 / 悬吊(s)
                <div className="mt-1 flex items-center gap-1.5">
                  <input
                    type="checkbox"
                    checked={hasPullupBar}
                    onChange={(e) => setHasPullupBar(e.target.checked)}
                    title="单杠"
                  />
                  <select
                    className="flex-1 rounded border hs-bd hs-bg px-1.5 py-1 text-xs hs-text"
                    value={pullupStage}
                    onChange={(e) => setPullupStage(Number(e.target.value))}
                  >
                    <option value={1}>S1 悬吊</option>
                    <option value={2}>S2 离心</option>
                    <option value={3}>S3 助力</option>
                    <option value={4}>S4 严格</option>
                  </select>
                  <input
                    type="number"
                    min={0}
                    max={300}
                    className="w-14 rounded border hs-bd hs-bg px-1.5 py-1 text-xs hs-text"
                    value={pullupHangSec}
                    onChange={(e) => setPullupHangSec(Number(e.target.value))}
                  />
                </div>
              </label>
              <label className="block text-xs hs-text-3">
                LTHR / 阈配速(s/km)
                <div className="mt-1 flex gap-1.5">
                  <input
                    type="number"
                    placeholder="LTHR"
                    className="w-1/2 rounded border hs-bd hs-bg px-2 py-1 text-xs hs-text"
                    value={lthrBpm}
                    onChange={(e) => setLthrBpm(e.target.value)}
                  />
                  <input
                    type="number"
                    placeholder="配速s"
                    className="w-1/2 rounded border hs-bd hs-bg px-2 py-1 text-xs hs-text"
                    value={ltPaceSec}
                    onChange={(e) => setLtPaceSec(e.target.value)}
                  />
                </div>
              </label>
            </div>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <button
              className="hs-btn hs-btn-primary"
              onClick={() => save.mutate()}
              disabled={save.isPending || testLlm.isPending}
            >
              {save.isPending ? '保存中…' : '保存运行配置'}
            </button>
            <button
              className="hs-btn"
              onClick={() => testLlm.mutate()}
              disabled={save.isPending || testLlm.isPending}
            >
              {testLlm.isPending ? '测试中…' : '测试当前模型连通性'}
            </button>
          </div>

          {notice && <p className="text-xs hs-text-2">{notice}</p>}
          {testNotice && (
            <p className={`text-xs ${testNotice.ok ? 'hs-text-2' : 'hs-text-p1'}`}>
              {testNotice.text}
            </p>
          )}
        </div>
      )}
    </Section>
  )
}
