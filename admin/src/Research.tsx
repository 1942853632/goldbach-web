import { useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { ArrowRight, Check, ExternalLink, GitBranch, Plus, Search, X } from 'lucide-react'
import { useConsole, useQuery } from './api'
import { Badge, CopyButton, Fields, Modal, Pager, State, num, time } from './ui'
import './research.css'

type Pair = { zh?: string; en?: string }
type Material = Pair & { url: string }
interface Desk {
  slug: string
  title_zh: string
  title_en: string
  visibility: string
  origin: string
  created_by: string
  summary_zh: string
  summary_en: string
  question_zh: string
  question_en: string
  formula: string
  background_zh: string
  background_en: string
  materials: Material[]
  open_tasks: number
  proved_tasks: number
  reserve_tasks: number
  total_tasks: number
}
type DeskOption = Pick<Desk, 'slug' | 'title_zh' | 'title_en' | 'visibility'>
interface Route {
  desk: string
  id: string
  title_zh: string
  title_en: string
  description_zh: string
  description_en: string
  feeds: string[]
  status: string
  requested_by: string
  reviewed_by: string
  review_note: string
}
interface Task {
  id: string
  desk: string
  status: string
  visibility: string
  origin: string
  route_id: string
  plain_statement: Pair
  brief: Pair
  statement: string
  module: string
  role: string
  depends_on: string[]
  imports: string[]
  points_base: number
  points: number
  readiness: string
  closed_reason: string
  author_handle: string
  source: string
  program: string
  updated_at: number
  hard_flag?: { reason_short: string; label: string; pending_review: boolean }
  reductions?: { id: string; premises: string[]; status: string }[]
  verified_proof?: { module: string; decl_name: string; verified_at: number }
}

const visibility = { public: '公开', reserve: '预留' }
const statuses = { open: '开放', proved: '已证明', refuted: '已反驳', closed: '已关闭' }
const reviews = { pending: '待审', approved: '已通过', rejected: '已驳回' }
const roles = { lemma: '引理', target: '目标', conditional: '条件命题', endpoint: '终点' }
const readiness = { ready: '就绪', deps_incomplete: '等待依赖', blocked_refuted: '依赖被反驳' }
const names: Record<string, string> = {
  ...visibility, ...statuses, ...reviews, ...roles, ...readiness, deleted: '已移除', seed: '内置', dynamic: '动态',
}
const label = (value: string) => Object.hasOwn(names, value) ? names[value] : value
const pathPart = encodeURIComponent
const text = (form: FormData, key: string) => String(form.get(key) ?? '').trim()
const list = (form: FormData, key: string) => [...new Set(text(form, key).split(/[,，\s]+/).filter(Boolean))]
const deskName = (desk: DeskOption) => desk.title_zh || desk.title_en || desk.slug
const pair = (form: FormData, key: string) => ({ zh: text(form, key + '_zh'), en: text(form, key + '_en') })
const settled = (t: Task) => ['proved', 'refuted'].includes(t.status)
const params = () => new URLSearchParams(window.location.hash.split('?')[1])

function Tag({ value }: { value: string }) {
  const tone = ['proved', 'approved', 'public'].includes(value) ? 'green'
    : ['reserve', 'pending'].includes(value) ? 'amber'
    : ['refuted', 'rejected'].includes(value) ? 'red' : value === 'open' ? 'blue' : 'gray'
  return <Badge tone={tone}>{label(value)}</Badge>
}

function options(dict: Record<string, string>) {
  return Object.entries(dict).map(([key, title]) => <option key={key} value={key}>{title}</option>)
}

function deskOptions(desks: DeskOption[], writable = false) {
  return desks.filter(d => !writable || d.visibility !== 'deleted').map(d =>
    <option key={d.slug} value={d.slug}>{deskName(d)}{d.visibility !== 'public' ? ' · ' + label(d.visibility) : ''}</option>)
}

function SearchField({ value, set, placeholder }: { value: string; set: (v: string) => void; placeholder: string }) {
  return <label className="rs-search"><Search size={16} /><input type="search" placeholder={placeholder}
    aria-label={placeholder} value={value} onChange={e => set(e.target.value)} /></label>
}

function PairFields({ name, title, zh, en, maxLength, rows, required }: {
  name: string; title: string; zh?: string; en?: string; maxLength?: number; rows?: number; required?: boolean
}) {
  return <>{(['zh', 'en'] as const).map(lang => {
    const attrs = { name: name + '_' + lang, defaultValue: (lang === 'zh' ? zh : en) || '', maxLength, required }
    return <label key={lang}>{title} · {lang === 'zh' ? '中文' : '英文'}{required && ' *'}
      {rows ? <textarea rows={rows} {...attrs} /> : <input {...attrs} />}</label>
  })}</>
}

type Mutation = { path: string; method?: 'POST' | 'PATCH'; body: Record<string, unknown> }
interface Action {
  title: string
  submit: string
  info?: ReactNode
  danger?: boolean
  note?: 'reason' | 'note'
  preview?: boolean
  build: (form: FormData) => Mutation
}
type OpenAction = (action: Action) => void

function ActionDialog({ action, close }: { action: Action; close: (saved?: boolean) => void }) {
  const { request, notify } = useConsole()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [checked, setChecked] = useState('')
  const [job, setJob] = useState('')
  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault()
    if (busy) return
    const preview = (e.nativeEvent as SubmitEvent).submitter?.getAttribute('value') === 'preview'
    setBusy(true)
    setError('')
    try {
      const data = new FormData(e.currentTarget)
      const { path, body, method = 'POST' } = action.build(data)
      if (action.note) body[action.note] = text(data, action.note)
      if (preview) body.dry_run = true
      const result = await request<{ validated?: number; job_id?: string; status?: string }>(path, method, body)
      if (preview) {
        setChecked(result.validated ? '静态校验通过，共 ' + result.validated + ' 项。尚未执行 Lean 检查。' : '校验通过，尚未写入。')
      } else if (result.status === 'checking' && result.job_id) {
        setJob(result.job_id)
      } else {
        notify(action.submit + '成功')
        close(true)
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
      setChecked('')
    } finally {
      setBusy(false)
    }
  }
  return <Modal title={job ? '已进入 Lean 检查队列' : action.title} wide={!action.note} onClose={() => !busy && close(Boolean(job))}>
    {job ? <div className="stack">
      <span>检查通过后自动发布，可用此作业编号查询进度。</span>
      <div className="actions"><code className="rs-code">{job}</code><CopyButton value={job} /></div>
      <div className="modal-actions"><a href={'#submissions?view=jobs&job_id='+pathPart(job)}>查看作业</a>
        <button className="primary" onClick={() => close(true)}>完成</button></div>
    </div> : <form className="stack" onSubmit={submit} onChange={() => { setChecked(''); setError('') }}>
      <fieldset className="rs-fields stack" disabled={busy}>
        {action.info}
        {action.note && <label className="rs-note">{action.note === 'note' ? '审核意见' : '操作原因'}
          <textarea name={action.note} rows={3} maxLength={500} placeholder="补充说明，便于后续审计" /></label>}
      </fieldset>
      {error && <div role="alert" className="error">{error}</div>}
      {checked && <span role="status" className="rs-success"><Check size={16} /> {checked}</span>}
      <div className="modal-actions">
        <button disabled={busy} type="button" onClick={() => close()}>取消</button>
        {action.preview && <button disabled={busy} value="preview" type="submit">仅校验</button>}
        <button disabled={busy} className={action.danger ? 'danger' : 'primary'} type="submit">
          {busy ? '正在处理…' : action.submit}
        </button>
      </div>
    </form>}
  </Modal>
}

function DeskFields({ desk }: { desk?: Desk }) {
  const dynamic = !desk || desk.origin === 'dynamic'
  const [materials, setMaterials] = useState(desk?.materials || [])
  return <div className="form-grid">
    {!desk && <>
      <label>研究桌标识 *
        <input name="slug" required maxLength={32} pattern="[a-z]+(-[a-z]+)*" placeholder="小写单词，使用连字符分隔" />
      </label>
      <label>可见性<select name="visibility" defaultValue="reserve">{options(visibility)}</select></label>
    </>}
    <PairFields title="名称" name="title" zh={desk?.title_zh} en={desk?.title_en} maxLength={160} required />
    {dynamic ? <>
      <label className="full">核心公式 *<input name="formula" className="mono" required maxLength={200} defaultValue={desk?.formula} /></label>
      <PairFields title="问题" name="question" zh={desk?.question_zh} en={desk?.question_en} maxLength={500} rows={2} required />
      <PairFields title="摘要" name="summary" zh={desk?.summary_zh} en={desk?.summary_en} maxLength={4000} rows={3} required />
      <PairFields title="研究背景" name="background" zh={desk?.background_zh} en={desk?.background_en} maxLength={4000} rows={3} />
      <div className="full actions">
        <button type="button" disabled={materials.length >= 16} onClick={() => setMaterials([...materials, { url: '' }])}>
          <Plus size={15} />添加参考资料
        </button><span className="muted">{materials.length} / 16</span>
      </div>
      {materials.map((m, i) => <div key={i} className="rs-material full">
        {(['zh', 'en', 'url'] as const).map(k =>
          <input key={k} name={k} required type={k === 'url' ? 'url' : 'text'} maxLength={k === 'url' ? 500 : 200}
            placeholder={{ zh: '中文标题', en: '英文标题', url: 'https://…' }[k]} aria-label={'参考资料 ' + (i + 1) + ' ' + k}
            value={m[k] || ''} onChange={e => setMaterials(materials.map((v, j) => i === j ? { ...v, [k]: e.target.value } : v))} />)}
        <button type="button" aria-label="移除资料" className="icon" onClick={() => setMaterials(materials.filter((_, j) => i !== j))}><X size={16} /></button>
      </div>)}
    </> : <>
      <PairFields title="简介" name="description" zh={desk.summary_zh} en={desk.summary_en} maxLength={4000} rows={3} />
      <span className="muted full">内置研究桌的问题、公式和研究背景由静态题库维护。</span>
    </>}
  </div>
}

function editDesk(desk?: Desk): Action {
  return {
    title: desk ? '编辑研究桌 · ' + desk.slug : '新建研究桌',
    submit: desk ? '保存修改' : '创建研究桌',
    preview: !desk,
    info: <DeskFields desk={desk} />,
    build: form => {
      const body: Record<string, unknown> = Object.fromEntries([...form.entries()].map(([k, v]) => [k, String(v).trim()]))
      if (!desk || desk.origin === 'dynamic') {
        const zh = form.getAll('zh'), en = form.getAll('en')
        body.materials = form.getAll('url').map((url, i) => ({ url, zh: zh[i], en: en[i] }))
        delete body.zh
        delete body.en
        delete body.url
      }
      return { path: desk ? '/api/v1/desks/' + pathPart(desk.slug) : '/api/v1/desks', method: desk ? 'PATCH' : 'POST', body }
    },
  }
}

type SectionProps = { open: OpenAction }
const deskPath = '/api/v1/desks?include_hidden=1'

function useResearchList<T>(path: string) {
  const list = useQuery<T & { desks?: DeskOption[] }>(path)
  // Older servers ignore the console view. Only those need a separate lookup.
  const legacy = list.data && !list.data.desks
  const fallback = useQuery<{ desks: DeskOption[] }>(legacy ? deskPath : null)
  const state = legacy ? fallback : list
  const current = list.data?.desks ?? fallback.data?.desks
  // Keep filter choices stable while paging. This state belongs to the
  // current page and is discarded on role changes, logout or a failed read.
  const [previous, setPrevious] = useState<DeskOption[]>()
  useEffect(() => { if (!state.loading) setPrevious(current) }, [state.loading, current])
  return { ...state, data: current ? list.data : undefined, desks: current ?? (state.loading ? previous : undefined) ?? [] }
}

function Desks({ open }: SectionProps) {
  const { isAdmin, canPublish, go } = useConsole()
  const result = useQuery<{ desks: Desk[] }>(deskPath)
  const [query, setQuery] = useState('')
  const [vis, setVis] = useState('')
  if (!result.data) return <State {...result} retry={result.reload} />
  const desks = result.data.desks
  const filtered = desks.filter(d => (!vis || vis === d.visibility)
    && [d.slug, d.title_zh, d.title_en].join(' ').toLowerCase().includes(query.trim().toLowerCase()))
  return <div className="stack">
    <div className="toolbar">
      <SearchField value={query} set={setQuery} placeholder="搜索研究桌名称或标识" />
      <select aria-label="研究桌可见性" value={vis} onChange={e => setVis(e.target.value)}>
        <option value="">全部状态</option>{options(visibility)}{isAdmin && <option value="deleted">已移除</option>}
      </select>
      {canPublish && <button className="primary rs-end" onClick={() => open(editDesk())}><Plus size={16} />新建研究桌</button>}
    </div>
    {filtered.length === 0 && <div className="panel padded muted">没有符合条件的研究桌</div>}
    <div className="rs-desks">
      {filtered.map(d => {
        const deleted = d.visibility === 'deleted'
        const editable = isAdmin || (canPublish && d.origin === 'dynamic' && !deleted)
        const next = d.visibility === 'reserve' ? 'public' : 'reserve'
        const change = deleted ? '恢复至预留' : next === 'public' ? '设为公开' : '转入预留'
        const path = '/api/v1/desks/' + pathPart(d.slug)
        return <section key={d.slug} className="panel rs-desk">
          <div className="panel-head">
            <div><h2>{deskName(d)}</h2><span className="muted mono">{d.slug}</span></div>
            <Tag value={d.visibility} />
          </div>
          <div className="rs-body stack">
            {d.formula && <div className="rs-formula">{d.formula}</div>}
            <div className="rs-blurb muted">{d.question_zh || d.summary_zh || d.title_en || label(d.origin)}</div>
            <div className="rs-counts">
              {Object.entries({ 总任务: d.total_tasks, 公开待解: d.open_tasks, 公开已证: d.proved_tasks, 预留: d.reserve_tasks }).map(([k, v]) =>
                <div key={k}><strong>{num(v)}</strong><span className="muted">{k}</span></div>)}
            </div>
            <div className="actions">
              <button onClick={() => go('tasks?desk=' + pathPart(d.slug))}>任务 <ArrowRight size={14} /></button>
              <button onClick={() => go('routes?desk=' + pathPart(d.slug))}><GitBranch size={14} />路线</button>
              {d.visibility === 'public' && <a className="rs-link" href={d.slug === 'goldbach' ? '/' : '/problems/' + pathPart(d.slug) + '/'}
                target="_blank" rel="noopener noreferrer">站点 <ExternalLink size={13} /></a>}
            </div>
          </div>
          {editable && <div className="rs-controls actions">
            {!deleted && <button className="ghost" onClick={() => open(editDesk(d))}>编辑</button>}
            {d.slug !== 'goldbach' && <button className="ghost" onClick={() => open({
              title: change + ' · ' + deskName(d), submit: change, note: 'reason',
              info: next === 'public' ? '该研究桌及其公开任务将展示在站点上。' : '该研究桌及其任务将仅对有权查看预留内容的成员可见。',
              build: () => ({ path: path + '/visibility', body: { visibility: next } }),
            })}>{change}</button>}
            {isAdmin && !deleted && d.slug !== 'goldbach' && <button className="ghost rs-remove rs-end" onClick={() => open({
              title: '移除研究桌 · ' + deskName(d), submit: '确认移除', danger: true, note: 'reason',
              info: '该研究桌及其 ' + num(d.total_tasks) + ' 个任务将被隐藏。保留原数据，管理员可将其恢复至预留。',
              build: () => ({ path: path + '/delete', body: { hard: false } }),
            })}>移除</button>}
          </div>}
        </section>
      })}
    </div>
  </div>
}

function Routes({ open }: SectionProps) {
  const { isAdmin, canPublish } = useConsole()
  const query = useResearchList<{ routes: Route[] }>('/api/v1/routes?view=console&status=' + (canPublish ? 'all' : 'approved'))
  const desks = query.desks
  const [desk, setDesk] = useState(params().get('desk') || '')
  const [status, setStatus] = useState(params().get('status') || '')
  const [search, setSearch] = useState('')
  const bySlug = new Map(desks.map(d => [d.slug, d]))
  const routes = (query.data?.routes || []).filter(r => bySlug.has(r.desk))
  const filtered = routes.filter(r => (!desk || desk === r.desk) && (!status || status === r.status)
    && [r.id, r.title_zh, r.title_en, r.requested_by].join(' ').toLowerCase().includes(search.trim().toLowerCase()))

  function edit(route?: Route) {
    open({
      title: route ? '编辑路线 · ' + route.id : '新建路线',
      submit: route ? '保存并通过' : '发布路线',
      info: <div className="form-grid">
        <label>研究桌
          <select name="desk" defaultValue={route?.desk || desk || 'goldbach'} disabled={!!route} required>{deskOptions(desks, true)}</select>
        </label>
        <label>路线标识 *
          <input name="id" required defaultValue={route?.id} readOnly={!!route} maxLength={64} pattern="[a-z0-9][a-z0-9\-]*" placeholder="小写字母、数字、连字符" />
        </label>
        <PairFields name="title" title="名称" zh={route?.title_zh} en={route?.title_en} maxLength={160} required />
        <PairFields name="description" title="说明" zh={route?.description_zh} en={route?.description_en} rows={4} />
        <label className="full">下游路线
          <input name="feeds" defaultValue={route?.feeds?.join(', ')} placeholder="填写同桌路线标识，以逗号分隔" />
        </label>
        <span className="full muted">{route ? '保存后此路线的状态将变为已通过。' : '新路线发布后立即生效。'}</span>
      </div>,
      build: form => {
        const slug = route?.desk || text(form, 'desk'), id = text(form, 'id')
        const current = routes.filter(r => r.desk === slug)
        if (!route && current.some(r => r.id === id)) throw new Error('本桌已存在同名路线，请改用编辑。')
        const feeds = list(form, 'feeds')
        for (const target of feeds) {
          if (target === id || (!route?.feeds.includes(target) && !current.some(r => r.id === target))) {
            throw new Error('请检查下游路线标识 ' + target)
          }
        }
        return { path: '/api/v1/routes', body: { ...Object.fromEntries(form), id, desk: slug, feeds } }
      },
    })
  }
  function review(route: Route, type: 'approve' | 'reject' | 'delete') {
    const submit = { approve: '通过路线', reject: '驳回路线', delete: '删除路线' }[type]
    open({
      title: submit + ' · ' + route.id, submit, danger: type !== 'approve', note: type === 'delete' ? 'reason' : 'note',
      info: <div><strong>{route.desk} / {route.title_zh || route.title_en}</strong><p>{{
        approve: '审核通过后，该路线将在所属研究桌生效。',
        reject: '该路线将从公开列表中移除。',
        delete: '删除不可撤销，关联任务将全部转入默认路线。',
      }[type]}</p></div>,
      build: () => ({ path: '/api/v1/routes/' + pathPart(route.desk) + '/' + pathPart(route.id) + '/' + type, body: {} }),
    })
  }
  return <section className="panel">
    <div className="panel-head">
      <div className="toolbar">
        <SearchField value={search} set={setSearch} placeholder="路线名称、标识或发起人" />
        <select value={desk} aria-label="所属研究桌" onChange={e => setDesk(e.target.value)}>
          <option value="">全部研究桌</option>{deskOptions(desks)}
        </select>
        <select value={status} aria-label="路线状态" onChange={e => setStatus(e.target.value)}>
          <option value="">全部状态</option>{options(reviews)}
        </select>
      </div>
      {canPublish && <button className="primary" disabled={!query.data} onClick={() => edit()}><Plus size={16} />新建路线</button>}
    </div>
    <State loading={query.loading} error={query.error} empty={!filtered.length} retry={query.reload} />
    {filtered.length > 0 && <div className="table-wrap"><table>
      <thead><tr><th>路线 · {num(filtered.length)}</th><th>所属研究桌</th><th>下游路线</th><th>状态 / 发起人</th>{isAdmin && <th>管理</th>}</tr></thead>
      <tbody>{filtered.map(r => {
        const d = bySlug.get(r.desk)!
        return <tr key={r.desk + '/' + r.id}>
          <td>
            <details className="rs-details">
              <summary>{r.title_zh || r.title_en || r.id}</summary>
              <p>{r.title_en}</p>
              <p>{r.description_zh || r.description_en || '暂无说明'}</p>
              {r.reviewed_by && <span className="muted">审核人 {r.reviewed_by}　{r.review_note}</span>}
            </details>
            <span className="muted mono">{r.id}</span>
          </td>
          <td>{deskName(d)}{d.visibility !== 'public' && <div><Tag value={d.visibility} /></div>}</td>
          <td><span className="mono rs-wrap">{r.feeds?.join(' · ') || '—'}</span></td>
          <td><Tag value={r.status} /><div className="muted">{r.requested_by || '—'}</div></td>
          {isAdmin && <td><div className="actions">
            {d.visibility !== 'deleted' && <>
              <button onClick={() => edit(r)}>编辑</button>
              {r.status !== 'approved' && <button onClick={() => review(r, 'approve')}>通过</button>}
              {r.status !== 'rejected' && <button onClick={() => review(r, 'reject')}>驳回</button>}
            </>}
            <button className="ghost rs-remove" onClick={() => review(r, 'delete')}>删除</button>
          </div></td>}
        </tr>
      })}</tbody>
    </table></div>}
  </section>
}

function TaskFields({ desks, desk, task, move }: { desks: DeskOption[]; desk: string; task?: Task; move?: boolean }) {
  const { isAdmin } = useConsole()
  const [target, setTarget] = useState(desks.find(d => d.slug === desk)?.slug || desks.find(d => d.slug === 'goldbach')?.slug || desks[0]?.slug)
  const [batch, setBatch] = useState(false)
  const routes = useQuery<{ routes: Route[] }>(!task || move ? '/api/v1/routes?status=all&desk=' + pathPart(target) : null)
  const active = (routes.data?.routes || []).filter(r => r.status === 'approved')
  return <div className="form-grid">
    {(!task || move) && <>
      <label>{move ? '目标研究桌' : '研究桌'}
        <select name="desk" required value={target} onChange={e => setTarget(e.target.value)}>{deskOptions(desks, true)}</select>
      </label>
      {!task && <label>录入方式<select value={batch ? 'batch' : 'single'} onChange={e => setBatch(e.target.value === 'batch')}>
        <option value="single">单条录入</option><option value="batch">批量 JSON</option>
      </select></label>}
    </>}
    {batch ? <>
      <label className="full">任务数组 · 最多 64 条
        <textarea name="batch" className="mono" rows={11} required placeholder={'[{"id":"L-' + target + '-…","statement":"…","visibility":"reserve"}]'} />
      </label>
      <span className="muted full">所有任务使用上方选择的研究桌。未指定 visibility 的条目按接口默认值公开。</span>
    </> : <>
      {!task && <>
        <label className="full">任务 ID *
          <input key={target} name="id" className="mono" defaultValue={'L-' + target + '-'} required maxLength={80}
            pattern={'L-' + target + '-[a-z0-9]+(-[a-z0-9]+)*'} title="保留研究桌前缀，后接使用连字符分隔的小写字母或数字" />
        </label>
        <label className="full">Lean 命题 *
          <textarea name="statement" className="mono" required maxLength={8000} placeholder="仅填写命题，不含 theorem 声明与证明" rows={5} />
        </label>
      </>}
      {(!task || move) && <>
        <label>路线
          <input key={target} name="route_id" defaultValue={task?.desk === target ? task.route_id : 'default'} list="rs-route-ids" />
          <datalist id="rs-route-ids">{active.map(r => <option value={r.id} key={r.id}>{r.title_zh}</option>)}</datalist>
        </label>
        <label>可见性<select name="visibility" defaultValue={task?.visibility || 'reserve'}>{options(visibility)}</select></label>
      </>}
      {(!task || isAdmin) && <>
        <label>研究计划<input name="program" defaultValue={task?.program} /></label>
        {(!task || !settled(task)) && <label>基础分<input name="points_base" type="number" min={1} max={isAdmin ? 100000 : 500}
          defaultValue={task?.points_base || 1} required /></label>}
      </>}
      {!move && <>
        <label>角色<select name="role" defaultValue={task?.role || 'lemma'}>{options(roles)}</select></label>
        <label>来源<input name="source" defaultValue={task?.source} /></label>
        <PairFields title="通俗陈述" name="plain" zh={task?.plain_statement?.zh} en={task?.plain_statement?.en} rows={2} />
        <PairFields title="任务摘要" name="brief" zh={task?.brief?.zh} en={task?.brief?.en} rows={2} />
        <label className="full">导入模块<input name="imports" defaultValue={task?.imports.join(', ')} placeholder="已验证的模块名称，以逗号分隔" /></label>
      </>}
      <label className="full">前置依赖<input name="depends_on" defaultValue={task?.depends_on.join(', ')} placeholder="任务 ID，以逗号分隔" /></label>
      {move && <label className="full">迁移说明<input name="reason" /></label>}
    </>}
    {!task && <span className="full muted">发布请求将进入 Lean 检查队列。通过后无法更改 ID 和命题。</span>}
    {move && <span className="full muted">变更研究桌将迁移关联记录，保留原任务 ID 和 Lean 模块名。</span>}
  </div>
}

function editTask(desks: DeskOption[], desk: string, task?: Task, move = false): Action {
  const path = '/api/v1/tasks' + (task ? '/' + pathPart(task.id) : '')
  return {
    title: task ? (move ? '移动任务 · ' : '编辑任务 · ') + task.id : '新建任务',
    submit: task ? (move ? '确认移动' : '保存修改') : '提交检查',
    preview: !task,
    info: <TaskFields desks={desks.filter(d => d.visibility !== 'deleted')} desk={desk} task={task} move={move} />,
    build: form => {
      const target = text(form, 'desk')
      if (form.has('batch')) {
        let tasks
        try { tasks = JSON.parse(text(form, 'batch')) } catch { throw new Error('请检查任务数组的 JSON 格式。') }
        if (!Array.isArray(tasks) || !tasks.length || tasks.length > 64 || tasks.some(t =>
          !t || typeof t !== 'object' || typeof t.id !== 'string' || typeof t.statement !== 'string'
          || (t.desk && t.desk !== target)
          || ['imports', 'depends_on'].some(k => k in t && !Array.isArray(t[k])))) {
          throw new Error('请填写 1 到 64 个包含 id 和 statement 的任务对象，确保研究桌一致且依赖及导入均为数组。')
        }
        return { path, body: { desk: target, tasks } }
      }
      const body: Record<string, unknown> = {}
      for (const key of ['id', 'statement', 'desk', 'route_id', 'visibility', 'source', 'role', 'program', 'reason']) {
        if (form.has(key)) body[key] = text(form, key)
      }
      if (form.has('points_base')) body.points_base = Number(text(form, 'points_base'))
      if (form.has('depends_on')) body.depends_on = list(form, 'depends_on')
      if (!move) {
        body.imports = list(form, 'imports')
        for (const key of ['plain_statement', 'brief'] as const) {
          const value = pair(form, key === 'plain_statement' ? 'plain' : 'brief')
          const before = task?.[key]
          if (!task || value.zh !== (before?.zh || '') || value.en !== (before?.en || '')) {
            body[key] = value
          }
        }
      }
      if (task) {
        // Avoid overriding untouched catalogue values on seed tasks.
        for (const key of Object.keys(body)) {
          const before = task[key as keyof Task]
          if (JSON.stringify(before) === JSON.stringify(body[key])) delete body[key]
        }
        if (!Object.keys(body).some(k => k !== 'reason')) throw new Error('尚未修改任何字段。')
      }
      return { path: move ? path + '/move' : path, method: task && !move ? 'PATCH' : 'POST', body }
    },
  }
}

function visibilityAction(tasks: Task[], next: string): Action {
  const count = tasks.length
  const submit = next === 'public' ? '设为公开' : '转入预留'
  return {
    title: submit + ' · ' + count + ' 个任务', note: 'reason', submit,
    info: <>
      <span>{next === 'public' ? '任务将对所有用户可见。所属研究桌未公开时，任务仍会隐藏。' : '任务将从公开题库中隐藏。'}</span>
      <div className="rs-code mono">{tasks.map(t => t.id).join('\n')}</div>
    </>,
    build: () => count === 1
      ? { path: '/api/v1/tasks/' + pathPart(tasks[0].id) + '/visibility', body: { visibility: next } }
      : { path: '/api/v1/tasks/batch-visibility', body: { task_ids: tasks.map(t => t.id), visibility: next } },
  }
}

function TaskDetail({ id, desks, open, close, jump }: SectionProps & {
  id: string; desks: DeskOption[]; close: () => void; jump: (id: string) => void
}) {
  const { isAdmin, canPublish, go } = useConsole()
  const path = '/api/v1/tasks/' + pathPart(id)
  const query = useQuery<Task>(path)
  const t = query.data
  const d = desks.find(d => d.slug === t?.desk)
  const editable = t && (isAdmin || (canPublish && t.origin !== 'seed'))
  const visibilityLabel = t?.visibility === 'public' ? '转入预留' : '设为公开'
  function change(action: Action) {
    close()
    open(action)
  }
  function taskLinks(ids: string[]) {
    return <div className="actions">{ids.map(tid => <button key={tid} className="mono rs-wrap" onClick={() => jump(tid)}>{tid}</button>)}</div>
  }
  return <Modal title={id} wide onClose={close}>
    <State loading={query.loading} error={query.error} retry={query.reload} />
    {t && <div className="stack">
      <div className="actions">
        <Tag value={t.status} /><Tag value={t.visibility} /><Badge>{label(t.origin)}</Badge>
        {t.hard_flag && <Badge tone="purple">{t.hard_flag.label} · {t.hard_flag.reason_short}</Badge>}
        <span className="rs-end muted">{num(t.points)} 分 · 基础 {num(t.points_base)} 分</span>
      </div>
      {t.closed_reason && <div className="muted rs-wrap">关闭原因　{t.closed_reason}</div>}
      {t.plain_statement?.zh && <strong>{String(t.plain_statement.zh)}</strong>}
      {t.plain_statement?.en && <span className="muted">{String(t.plain_statement.en)}</span>}
      <div>
        <div className="actions"><span className="muted mono rs-wrap">{t.module}</span><CopyButton value={t.statement} /></div>
        <pre className="rs-code">{t.statement}</pre>
      </div>
      <Fields items={[
        ['研究桌', d ? deskName(d) : t.desk], ['路线', t.route_id], ['角色', label(t.role)],
        ['就绪状态', label(t.readiness)], ['发布人', t.author_handle || '—'], ['更新时间', time(t.updated_at)],
        ['来源', t.source || '—'], ['研究计划', t.program || '—'],
      ]} />
      {(t.brief?.zh || t.brief?.en) && <div>{String(t.brief.zh || t.brief.en)}</div>}
      {!!t.imports.length && <div><p className="muted">导入模块</p><div className="mono rs-wrap">{t.imports.join(' · ')}</div></div>}
      {!!t.depends_on.length && <div><p className="muted">前置任务</p>{taskLinks(t.depends_on)}</div>}
      {t.reductions?.map(r => <div key={r.id}><p className="muted">归约 · {r.status}</p>{taskLinks(r.premises)}</div>)}
      {t.verified_proof && <div className="rs-code"><strong>已验证证明 · {time(t.verified_proof.verified_at)}</strong>
        <div className="mono">{t.verified_proof.module} / {t.verified_proof.decl_name}</div></div>}
      <div className="actions">
        <button onClick={() => go('submissions?task_id=' + pathPart(t.id))}>提交记录</button>
        {canPublish && <button onClick={() => go('flags?task_id=' + pathPart(t.id))}>标记审核</button>}
      </div>
      {editable && <div className="actions rs-controls">
        <button onClick={() => change(editTask(desks, t.desk, t))}>编辑任务</button>
        {isAdmin && <>
          <button onClick={() => change(editTask(desks, t.desk, t, true))}>移动任务</button>
          <button onClick={() => change(visibilityAction([t], t.visibility === 'public' ? 'reserve' : 'public'))}>{visibilityLabel}</button>
        </>}
        {!settled(t) && <>
          <button onClick={() => change({
            title: (t.status === 'closed' ? '重新开放 · ' : '关闭任务 · ') + t.id,
            submit: t.status === 'closed' ? '重新开放' : '关闭任务', danger: t.status !== 'closed', note: 'reason',
            info: t.status === 'closed' ? '该任务将重新接受提交。' : '关闭后停止接受提交，保留历史数据。',
            build: () => ({ path: path + (t.status === 'closed' ? '/reopen' : '/close'), body: {} }),
          })}>{t.status === 'closed' ? '重新开放' : '关闭任务'}</button>
          {t.origin !== 'seed' && <button className="ghost rs-remove rs-end" onClick={() => change({
            title: '删除任务 · ' + t.id, submit: '确认删除', danger: true, note: 'reason',
            info: '将从题库移除此任务，快照归入审计记录。删除后无法直接恢复。',
            build: () => ({ path: path + '/delete', body: {} }),
          })}>删除任务</button>}
        </>}
      </div>}
    </div>}
  </Modal>
}

const pageSize = 20

function Tasks({ open }: SectionProps) {
  const { isAdmin, canPublish, revision } = useConsole()
  const initial = params()
  const [field, setField] = useState(initial.get('q') || '')
  const [filters, setFilters] = useState({
    q: field, desk: initial.get('desk') || '', visibility: initial.get('visibility') || (canPublish ? 'all' : 'public'),
    status: initial.get('status') || 'all', ready_only: initial.get('ready_only') || '0',
  })
  const [offset, setOffset] = useState(0)
  const [detail, setDetail] = useState('')
  const [ids, setIds] = useState<string[]>([])
  useEffect(() => setIds([]), [revision])
  const search = new URLSearchParams({ ...filters, offset: String(offset), limit: String(pageSize) })
  const query = useResearchList<{ tasks: Task[]; total: number }>('/api/v1/tasks?view=console&' + search)
  const desks = query.desks
  const tasks = query.data?.tasks || []
  const selected = tasks.filter(t => ids.includes(t.id))
  const bySlug = new Map(desks.map(d => [d.slug, d]))
  function page(offset: number) {
    setOffset(offset)
    setIds([])
  }
  function filter(change: Partial<typeof filters>) {
    setFilters({ ...filters, ...change })
    page(0)
  }
  return <section className="panel">
    <div className="panel-head">
      <form className="toolbar" onSubmit={e => { e.preventDefault(); filter({ q: field.trim() }) }}>
        <SearchField value={field} set={v => { setField(v); if (!v && filters.q) filter({ q: '' }) }} placeholder="任务 ID、命题或关键词" />
        <button>查询</button>
        <select aria-label="研究桌" value={filters.desk} onChange={e => filter({ desk: e.target.value })}>
          <option value="">全部研究桌</option>{deskOptions(desks)}
        </select>
        <select aria-label="任务状态" value={filters.status} onChange={e => filter({ status: e.target.value })}>
          <option value="all">全部状态</option>{options(statuses)}
        </select>
        {canPublish && <select aria-label="可见性" value={filters.visibility} onChange={e => filter({ visibility: e.target.value })}>
          <option value="all">全部可见性</option>{options(visibility)}
        </select>}
        <label className="rs-check"><input type="checkbox" checked={filters.ready_only === '1'}
          onChange={e => filter({ ready_only: e.target.checked ? '1' : '0' })} />仅就绪</label>
      </form>
      {canPublish && <button className="primary" disabled={!desks.some(d => d.visibility !== 'deleted')}
        onClick={() => open(editTask(desks, bySlug.get(filters.desk)?.visibility === 'deleted' ? '' : filters.desk))}>
        <Plus size={16} />新建任务
      </button>}
    </div>
    {isAdmin && selected.length > 0 && <div className="actions rs-selection">
      <strong>已选 {selected.length} 项</strong>
      <button onClick={() => open(visibilityAction(selected, 'public'))}>设为公开</button>
      <button onClick={() => open(visibilityAction(selected, 'reserve'))}>转入预留</button>
      <button className="ghost" onClick={() => setIds([])}>取消选择</button>
    </div>}
    <State loading={query.loading} error={query.error} empty={!tasks.length} retry={query.reload} />
    {!!tasks.length && <div className="table-wrap"><table>
      <thead><tr>
        {isAdmin && <th><input type="checkbox" aria-label="选择本页任务" checked={selected.length === tasks.length}
          onChange={e => setIds(e.target.checked ? tasks.map(t => t.id) : [])} /></th>}
        <th>任务</th><th>研究桌 / 路线</th><th>状态</th><th>可见性</th><th>分值</th><th>管理</th>
      </tr></thead>
      <tbody>{tasks.map(t => {
        const d = bySlug.get(t.desk)
        return <tr key={t.id}>
          {isAdmin && <td><input type="checkbox" aria-label={'选择 ' + t.id} checked={ids.includes(t.id)}
            onChange={e => setIds(e.target.checked ? [...ids, t.id] : ids.filter(i => i !== t.id))} /></td>}
          <td>
            <button className="rs-task mono" onClick={() => setDetail(t.id)}>{t.id}</button>
            <div className="muted rs-excerpt">{String(t.plain_statement?.zh || t.plain_statement?.en || t.statement)}</div>
          </td>
          <td>{d ? deskName(d) : t.desk}<div className="mono muted rs-wrap">{t.route_id}</div></td>
          <td><Tag value={t.status} />{t.hard_flag && <> <Badge tone="purple">{t.hard_flag.pending_review ? '难题待审' : '超难'}</Badge></>}
            {t.status === 'open' && <div className="muted">{label(t.readiness)}</div>}</td>
          <td><Tag value={t.visibility} />{d && d.visibility !== 'public' && <div className="muted">研究桌 · {label(d.visibility)}</div>}</td>
          <td>{num(t.points)}</td>
          <td><button onClick={() => setDetail(t.id)}>详情 <ArrowRight size={14} /></button></td>
        </tr>
      })}</tbody>
    </table></div>}
    {query.data && <Pager total={query.data.total} limit={pageSize} offset={offset} setOffset={page} />}
    {detail && <TaskDetail id={detail} jump={setDetail} close={() => setDetail('')} desks={desks} open={open} />}
  </section>
}

export default function Research({ page }: { page: 'desks' | 'routes' | 'tasks' }) {
  const { refresh } = useConsole()
  const [action, setAction] = useState<Action>()
  const Section = { desks: Desks, routes: Routes, tasks: Tasks }[page]
  return <div className="rs-page">
    <Section key={location.hash} open={setAction} />
    {action && <ActionDialog action={action} close={saved => { setAction(undefined); if (saved) refresh() }} />}
  </div>
}
