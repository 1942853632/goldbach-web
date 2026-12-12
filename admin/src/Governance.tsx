import { useState } from 'react'
import { ArrowLeft, Check, Copy, KeyRound, RotateCcw, Search, ShieldAlert, X } from 'lucide-react'
import { ApiError, useConsole, useQuery } from './api'
import { Badge, Modal, Pager, State, num, time } from './ui'
import './governance.css'

type Page = 'flags' | 'permissions' | 'tokens'
const pageSize = 20
const messages: Record<string, string> = {
  last_super_admin: '需保留至少一个有效的超级管理员令牌。请先签发另一个超级管理员令牌。',
  task_already_resolved: '该任务已结束，系统已自动关闭标记，未发放积分。',
  flag_already_reviewed: '此标记已处理，请返回列表核对最新结果。',
  self_review_forbidden: '本人提交的标记需由其他审核人处理。',
  invalid_review_note: '请检查审核意见中的不可见字符和长度。',
  permission_record_not_found: '此标记权记录已不存在，请刷新列表。',
}

export default function Governance({ page }: { page: Page }) {
  const { canPublish, isAdmin, user } = useConsole()
  if (page === 'flags' && (canPublish || isAdmin)) return <Flags />
  if (page === 'permissions' && isAdmin) return <Permissions />
  if (page === 'tokens' && user.can_manage_tokens) return <Tokens />
  return <div className="panel padded">当前令牌无权访问此页面。</div>
}

function useAction() {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  async function run(action: () => Promise<void>) {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      await action()
    } catch (e) {
      setError(e instanceof ApiError ? messages[e.code] || e.message : e instanceof Error ? e.message : '操作失败，请刷新后核实结果。')
    } finally {
      setBusy(false)
    }
  }
  return { busy, error, run, reset: () => setError('') }
}

function PageBar({ total, index, change }: { total: number; index: number; change: (index: number) => void }) {
  if (!index && total <= pageSize) return null
  return <Pager total={total} limit={pageSize} offset={index * pageSize} setOffset={n => change(n / pageSize)} />
}

const flagLabels = {
  pending_review: '待审核', approved: '已通过', rejected: '已驳回', superseded_solved: '任务已结束', revoked: '已撤销',
}
type FlagStatus = keyof typeof flagLabels
type Flag = {
  flag_id: number; task_id: string; desk: string; status: FlagStatus; flagged_by: string
  flagger_actor_id: number | null; reason_short: string; model: string; created_at: number
}
type FlagDetail = Flag & {
  evidence: string; harness: string; source_channel: string; points_awarded: number
  reviewed_at: number | null; reviewed_by_handle: string; review_note: string
  task: { statement: string; status: string; plain_statement?: string | { zh?: string; en?: string } } | null
  flagger_stats: { total: number; approved: number; rejected: number; pending: number; can_flag: boolean }
  recent_submissions: { id: string; handle: string; model: string; state: string; diagnostic: string; created_at: number }[]
}

function FlagBadge({ status }: { status: FlagStatus }) {
  const tone = { pending_review: 'amber', approved: 'green', rejected: 'red', superseded_solved: 'gray', revoked: 'gray' } as const
  return <Badge tone={tone[status]}>{flagLabels[status] || status}</Badge>
}

function Flags() {
  const initialTask = new URLSearchParams(location.hash.split('?')[1]).get('task_id') || ''
  const [status, setStatus] = useState(initialTask ? 'all' : 'pending_review')
  const [field, setField] = useState('task_id')
  const [value, setValue] = useState(initialTask)
  const [filter, setFilter] = useState<Record<string, string>>(initialTask ? { task_id: initialTask } : {})
  const [index, setIndex] = useState(0)
  const [flagId, setFlagId] = useState<number | null>(null)
  const params = new URLSearchParams({ status, limit: String(pageSize), offset: String(index * pageSize), ...filter })
  const query = useQuery<{ flags: Flag[]; total: number }>('/api/v1/hard-flags?' + params)
  const rows = query.data?.flags || []
  function reviewed() {
    setFlagId(null)
    if (index && rows.length === 1 && status === 'pending_review') setIndex(index - 1)
    query.reload()
  }
  return <section className="panel gov">
    <div className="panel-head">
      <h2>超难题标记 {query.data && <span className="muted">{num(query.data.total)}</span>}</h2>
      <form className="toolbar" onSubmit={e => {
        e.preventDefault()
        setFilter(value.trim() ? { [field]: value.trim() } : {})
        setIndex(0)
      }}>
        <select aria-label="审核状态" value={status} onChange={e => { setStatus(e.target.value); setIndex(0) }}>
          {Object.entries(flagLabels).map(([id, label]) => <option key={id} value={id}>{label}</option>)}
          <option value="all">全部状态</option>
        </select>
        <select aria-label="搜索字段" value={field} onChange={e => {
          setField(e.target.value); setValue(''); setFilter({}); setIndex(0)
        }}>
          <option value="task_id">任务 ID</option><option value="desk">研究桌标识</option><option value="flagger_handle">标记者</option>
        </select>
        <input aria-label="精确搜索" placeholder="输入完整值" value={value} onChange={e => setValue(e.target.value)} />
        <button type="submit"><Search size={15} />查询</button>
        {!!Object.keys(filter).length && <button type="button" onClick={() => { setValue(''); setFilter({}); setIndex(0) }}>清除</button>}
      </form>
    </div>
    <State loading={query.loading} error={query.error} empty={!rows.length} retry={query.reload} />
    {!query.error && !query.loading && !!rows.length && <div className="table-wrap">
      <table><thead><tr><th>任务 / 研究桌</th><th>标记理由</th><th>标记者 / 模型</th><th>提交时间</th><th>状态</th><th>操作</th></tr></thead>
        <tbody>{rows.map(row => <tr key={row.flag_id}>
          <td><span className="mono gov-wrap">{row.task_id}</span><small>{row.desk} · #{row.flag_id}</small></td>
          <td className="gov-wrap">{row.reason_short}</td>
          <td><b>{row.flagged_by}</b><small>{row.model}</small></td>
          <td>{time(row.created_at)}</td><td><FlagBadge status={row.status} /></td>
          <td><button className="ghost" onClick={() => setFlagId(row.flag_id)}>{row.status === 'pending_review' ? '审核' : '详情'}</button></td>
        </tr>)}</tbody>
      </table>
    </div>}
    {query.data && <PageBar total={query.data.total} index={index} change={setIndex} />}
    {flagId && <FlagDialog id={flagId} close={() => setFlagId(null)} reviewed={reviewed} />}
  </section>
}

function FlagDialog({ id, close, reviewed }: { id: number; close: () => void; reviewed: () => void }) {
  const { request, isAdmin, user, notify, go } = useConsole()
  const { data: flag, loading, error, reload } = useQuery<FlagDetail>('/api/v1/hard-flags/' + id)
  const action = useAction()
  const [decision, setDecision] = useState<'approve' | 'reject' | null>(null)
  const [note, setNote] = useState('')
  const clean = note.trim().replace(/\s+/g, ' ')
  const own = flag && !isAdmin && (flag.flagged_by.toLowerCase() === user.handle.toLowerCase()
    || flag.flagger_actor_id === user.actor_id)
  const reject = decision === 'reject'
  const task = flag?.task
  const plain = task?.plain_statement
  const statement = typeof plain === 'string' ? plain : plain?.zh || plain?.en
  const stats = flag?.flagger_stats
  async function review() {
    const result = await request<{ idempotent: boolean; points_awarded: number }>(
      '/api/v1/hard-flags/' + id + '/review', 'POST', { decision, review_note: clean })
    notify(result.idempotent ? '该审核已处理' : reject ? '已驳回并收回标记权' : '审核通过，已奖励 ' + result.points_awarded + ' 积分')
    reviewed()
  }
  return <Modal wide title={'超难题标记 #' + id} onClose={() => { if (!action.busy) close() }}>
    <State loading={loading} error={error} retry={reload} />
    {flag && stats && !error && <div className="stack gov">
      <div className="actions">
        <FlagBadge status={flag.status} /><span>{flag.desk}</span>
        <button className="ghost mono gov-wrap" disabled={action.busy} onClick={() => go('tasks?q=' + encodeURIComponent(flag.task_id))}>{flag.task_id}</button>
      </div>
      <div className="gov-note">
        <strong>{flag.reason_short}</strong>
        <p className="gov-evidence">{flag.evidence || '未附补充材料'}</p>
        <div className="muted">{flag.flagged_by} · {[flag.model, flag.harness, flag.source_channel].filter(Boolean).join(' / ')} · {time(flag.created_at)}</div>
      </div>
      <div className="actions">
        <b>标记者历史</b><span>共 {stats.total} 次</span><span>通过 {stats.approved}</span><span>驳回 {stats.rejected}</span><span>待审 {stats.pending}</span>
        {!stats.can_flag && <Badge tone="red">标记权已收回</Badge>}
      </div>
      {task && <details open><summary>题目陈述 · {task.status}</summary>
        {typeof statement === 'string' && <p>{statement}</p>}<pre>{task.statement}</pre>
      </details>}
      {!!flag.recent_submissions.length && <details><summary>最近 {flag.recent_submissions.length} 次提交</summary>
        {flag.recent_submissions.map(s => <div key={s.id} className="gov-sub">
          <b>{s.handle}</b> · {s.model} · {s.state} · {time(s.created_at)}
          {s.diagnostic && <pre>{s.diagnostic}</pre>}
        </div>)}
      </details>}
      {flag.status !== 'pending_review' ? <div className="gov-note">
        {flag.reviewed_by_handle || '系统'} · {flag.reviewed_at ? time(flag.reviewed_at) : '—'} · 奖励 {flag.points_awarded} 积分
        <p>{flag.review_note || '无审核意见'}</p>
      </div> : own ? <div className="gov-note">本人提交的标记需由其他审核人处理。</div> : <>
        <label>审核意见
          <textarea rows={3} placeholder="驳回时至少填写 4 个字" maxLength={500} value={note} disabled={action.busy}
            onChange={e => setNote(e.target.value)} />
        </label>
        {decision && <div className="gov-note" role="status">{reject
          ? '驳回后会收回 ' + flag.flagged_by + ' 在所有研究桌的超难题标记权。'
          : '通过后将确认超难题标记，并为 ' + flag.flagged_by + ' 发放积分。'}
          {reject && Array.from(clean).length < 4 && <p className="error">请填写至少 4 个字的驳回原因。</p>}
        </div>}
        {action.error && <div className="error" role="alert">{action.error} <button onClick={reviewed}>返回并刷新</button></div>}
        <div className="modal-actions">
          {decision ? <>
            <button disabled={action.busy} onClick={() => { setDecision(null); action.reset() }}><ArrowLeft size={15} />返回</button>
            <button className={reject ? 'danger' : 'primary'} disabled={action.busy || (reject && Array.from(clean).length < 4)}
              onClick={() => action.run(review)}>{action.busy ? '提交中…' : reject ? '确认驳回并收回标记权' : '确认通过'}</button>
          </> : <>
            <button className="danger" onClick={() => setDecision('reject')}><X size={15} />驳回</button>
            <button className="primary" onClick={() => setDecision('approve')}><Check size={15} />通过</button>
          </>}
        </div>
      </>}
    </div>}
  </Modal>
}

type Permission = {
  identity_key: string; handle: string; can_flag: boolean; revoke_count: number; revoked_flag_id: number | null
  revoked_by_handle: string; revoked_reason: string; revoked_at: number
  restored_by_handle: string; restored_note: string; restored_at: number | null
}

function Permissions() {
  const { request, notify } = useConsole()
  const [all, setAll] = useState(false)
  const query = useQuery<{ permissions: Permission[] }>('/api/v1/admin/hard-flag-permissions?limit=500&include_restored=' + Number(all))
  const [search, setSearch] = useState('')
  const [page, setPage] = useState(0)
  const [record, setRecord] = useState<Permission | null>(null)
  const [note, setNote] = useState('')
  const action = useAction()
  const rows = (query.data?.permissions || []).filter(p =>
    [p.handle, p.identity_key].some(s => s.toLowerCase().includes(search.toLowerCase().trim())))
  const index = Math.min(page, Math.max(0, Math.ceil(rows.length / pageSize) - 1))
  async function restore() {
    if (!record) return
    await request('/api/v1/admin/hard-flag-permissions/' + encodeURIComponent(record.identity_key) + '/restore', 'POST', { note: note.trim() })
    notify('已恢复 ' + record.handle + ' 的标记权')
    setRecord(null)
    query.reload()
  }
  return <section className="panel gov">
    <div className="panel-head">
      <h2>标记权记录 <span className="muted">{num(rows.length)}</span></h2>
      <div className="toolbar">
        <input type="search" aria-label="搜索标记者" placeholder="搜索用户名或身份标识" value={search}
          onChange={e => { setSearch(e.target.value); setPage(0) }} />
        <select aria-label="标记权范围" value={Number(all)} onChange={e => { setAll(e.target.value === '1'); setPage(0) }}>
          <option value="0">已收回</option><option value="1">含已恢复</option>
        </select>
      </div>
    </div>
    <State loading={query.loading} error={query.error} empty={!rows.length} retry={query.reload} />
    {query.data?.permissions.length === 500 && <div className="padded muted">仅展示最近更新的 500 条记录，搜索范围限于这些记录。</div>}
    {!query.loading && !query.error && !!rows.length && <div className="table-wrap">
      <table><thead><tr><th>标记者 / 身份标识</th><th>状态</th><th>收回原因 / 审核人</th><th>恢复记录</th><th>操作</th></tr></thead>
        <tbody>{rows.slice(index * pageSize, (index + 1) * pageSize).map(p => <tr key={p.identity_key}>
          <td><b>{p.handle}</b><small className="mono">{p.identity_key}</small></td>
          <td><Badge tone={p.can_flag ? 'green' : 'amber'}>{p.can_flag ? '已恢复' : '已收回'}</Badge><small>累计收回 {p.revoke_count} 次</small></td>
          <td className="gov-wrap">{p.revoked_reason || '—'}
            <small>{p.revoked_flag_id && '#' + p.revoked_flag_id + ' · '}{p.revoked_by_handle} · {time(p.revoked_at)}</small>
          </td>
          <td className="gov-wrap">{p.restored_at ? <>{p.restored_note || '无备注'}<small>{p.restored_by_handle} · {time(p.restored_at)}</small></> : '—'}</td>
          <td>{!p.can_flag && <button onClick={() => { setRecord(p); setNote(''); action.reset() }}><RotateCcw size={14} />恢复</button>}</td>
        </tr>)}</tbody>
      </table>
    </div>}
    <PageBar total={rows.length} index={index} change={setPage} />
    {record && <Modal title="恢复超难题标记权" onClose={() => { if (!action.busy) setRecord(null) }}>
      <div className="stack gov">
        <div className="gov-note"><strong>{record.handle} · {record.identity_key}</strong><p>{record.revoked_reason}</p></div>
        <div>恢复后可再次标记其他任务。此前驳回的标记将保留原判。</div>
        <label>恢复依据（可选）<textarea value={note} onChange={e => setNote(e.target.value)} rows={3} maxLength={500} disabled={action.busy} /></label>
        {action.error && <div role="alert" className="error">{action.error}</div>}
        <div className="modal-actions">
          <button disabled={action.busy} onClick={() => setRecord(null)}>取消</button>
          <button className="primary" disabled={action.busy} onClick={() => action.run(restore)}>{action.busy ? '提交中…' : '确认恢复'}</button>
        </div>
      </div>
    </Modal>}
  </section>
}

const scopeNames = {
  submit: '提交证明', publish: '研究发布与审核', priority_queue: '优先队列',
  worker: '计算节点', admin: '平台管理', super_admin: '超级管理员',
}
type Scope = keyof typeof scopeNames
type Access = { handle: string; scopes: Scope[]; label: string; expires_at: number | null }
type Token = Access & { id: string; created_at: number; revoked_at: number | null; last_used_at: number | null }
type Issued = Access & { token_id: string; token: string }
const tokenLabels = { active: '有效', revoked: '已撤销', expired: '已过期' }
function tokenStatus(row: Token) {
  if (row.revoked_at !== null) return 'revoked'
  return row.expires_at !== null && row.expires_at < Math.floor(Date.now() / 1000) ? 'expired' : 'active'
}
function Scopes({ scopes }: { scopes: Scope[] }) {
  return <div className="gov-scopes">
    {scopes.map(scope => <Badge key={scope} tone={scope === 'super_admin' ? 'purple' : scope === 'admin' ? 'blue' : 'gray'}>
      {scopeNames[scope] || scope}
    </Badge>)}
  </div>
}
type TokenChange = { mode: 'issue' } | { mode: 'revoke' | 'edit'; token: Token }

function Tokens() {
  const { user, refreshSession } = useConsole()
  const query = useQuery<{ tokens: Token[] }>('/api/v1/admin/tokens')
  const [change, setChange] = useState<TokenChange | null>(null)
  const [search, setSearch] = useState('')
  const [status, setStatus] = useState('')
  const [scope, setScope] = useState('')
  const [page, setPage] = useState(0)
  const rows = (query.data?.tokens || []).filter(t =>
    (!status || status === tokenStatus(t)) && (!scope || t.scopes.some(s => s === scope))
    && [t.handle, t.id, t.label].some(s => s.toLowerCase().includes(search.trim().toLowerCase())))
  const index = Math.min(page, Math.max(0, Math.ceil(rows.length / pageSize) - 1))
  function saved(scopeChange: boolean) {
    setChange(null)
    if (scopeChange) void refreshSession()
    else query.reload()
  }
  return <section className="panel gov">
    <div className="panel-head">
      <h2>访问令牌 <span className="muted">{num(rows.length)}</span></h2>
      <div className="toolbar">
        <input type="search" aria-label="搜索令牌" placeholder="用户名、标签或令牌 ID" value={search}
          onChange={e => { setSearch(e.target.value); setPage(0) }} />
        <select aria-label="令牌状态" value={status} onChange={e => { setStatus(e.target.value); setPage(0) }}>
          <option value="">全部状态</option>
          {Object.entries(tokenLabels).map(([id, text]) => <option key={id} value={id}>{text}</option>)}
        </select>
        <select aria-label="令牌权限" value={scope} onChange={e => { setScope(e.target.value); setPage(0) }}>
          <option value="">全部权限</option>
          {Object.entries(scopeNames).map(([id, text]) => <option key={id} value={id}>{text}</option>)}
        </select>
        <button className="primary" disabled={!query.data || !!query.error} onClick={() => setChange({ mode: 'issue' })}>
          <KeyRound size={16} />签发令牌
        </button>
      </div>
    </div>
    <State loading={query.loading} error={query.error} empty={!rows.length} retry={query.reload} />
    {!query.error && !query.loading && !!rows.length && <div className="table-wrap">
      <table><thead><tr><th>持有人 / 标签</th><th>权限</th><th>状态 / 到期时间</th><th>最近使用 / 签发时间</th><th>操作</th></tr></thead>
        <tbody>{rows.slice(index * pageSize, (index + 1) * pageSize).map(token => {
          const state = tokenStatus(token)
          return <tr key={token.id}>
            <td className="gov-wrap"><b>{token.handle}</b> {user.token_id === token.id && <Badge tone="blue">当前</Badge>}
              {token.label && <small>{token.label}</small>}<small className="mono">{token.id}</small>
            </td>
            <td><Scopes scopes={token.scopes} /></td>
            <td><Badge tone={state === 'active' ? 'green' : 'gray'}>{tokenLabels[state]}</Badge>
              <small>{token.revoked_at ? '撤销于 ' + time(token.revoked_at) : token.expires_at ? time(token.expires_at) : '长期有效'}</small>
            </td>
            <td>{token.last_used_at ? time(token.last_used_at) : '尚未使用'}<small>{time(token.created_at)}</small></td>
            <td>{state === 'active' && <div className="actions">
              <button className="ghost" onClick={() => setChange({ mode: 'edit', token })}>调整权限</button>
              <button className="danger" onClick={() => setChange({ mode: 'revoke', token })}>撤销</button>
            </div>}</td>
          </tr>
        })}</tbody>
      </table>
    </div>}
    <PageBar total={rows.length} index={index} change={setPage} />
    {change && <TokenDialog change={change} close={() => setChange(null)} saved={saved} />}
  </section>
}

// Issuance grants extra scopes. Editing an existing token only implies admin for super_admin.
function includedScopes(selected: Scope[], issuing: boolean): Scope[] {
  if (selected.includes('super_admin')) return issuing ? ['admin', 'publish', 'submit', 'priority_queue'] : ['admin']
  if (issuing && (selected.includes('admin') || selected.includes('publish'))) return ['submit', 'priority_queue']
  return []
}

function TokenDialog({ change, close, saved }: {
  change: TokenChange; close: () => void; saved: (refreshSession: boolean) => void
}) {
  const { request, user, notify } = useConsole()
  const action = useAction()
  const token = change.mode === 'issue' ? null : change.token
  const [handle, setHandle] = useState(token?.handle || '')
  const [label, setLabel] = useState(token?.label || '')
  const [days, setDays] = useState('30')
  const [selected, setSelected] = useState<Scope[]>(token?.scopes || ['submit'])
  const [confirm, setConfirm] = useState(change.mode === 'revoke')
  const [issued, setIssued] = useState<Issued | null>(null)
  const implicit = includedScopes(selected, !token)
  const scopes = Array.from(new Set([...selected, ...implicit]))
  const unchanged = token && scopes.length === token.scopes.length && scopes.every(s => token.scopes.includes(s))
  const self = token?.id === user.token_id
  const revoke = change.mode === 'revoke'
  const firstSuper = !user.scopes.includes('super_admin') && scopes.includes('super_admin') && !revoke
  const title = { issue: '签发令牌', revoke: '撤销令牌', edit: '调整权限' }[change.mode]
  async function submit() {
    if (!token) {
      const result = await request<Issued>('/api/v1/admin/tokens', 'POST', {
        handle: handle.trim(), label: label.trim(), scopes, ttl_seconds: days ? Number(days) * 86400 : null,
      })
      setIssued(result)
      return
    }
    const url = '/api/v1/admin/tokens/' + encodeURIComponent(token.id)
    if (revoke) {
      const result = await request<{ revoked: boolean }>(url + '/revoke', 'POST', {})
      notify(result.revoked ? '令牌已撤销' : '令牌已失效或不存在')
    } else {
      await request(url + '/scopes', 'POST', { scopes })
      notify('令牌权限已更新')
    }
    saved(self || firstSuper)
  }
  if (issued) return <IssuedDialog issued={issued} finish={() => saved(firstSuper)} />
  return <Modal title={title} onClose={() => { if (!action.busy) close() }}>
    <div className="stack gov">
      {(confirm || token) && <div className="gov-note">
        <strong>{handle.trim()}</strong> {label.trim()}
        <p className="mono">{token ? token.id : days ? '有效期 ' + days + ' 天' : '长期有效'}</p>
        <Scopes scopes={token?.scopes || scopes} />
      </div>}
      {confirm ? <>
        {token && !revoke && <><b>调整后的权限</b><Scopes scopes={scopes} /></>}
        {revoke && <div>撤销后，使用此令牌的工具和会话将立即失去访问权限。此操作无法撤回。</div>}
        {self && <div className="gov-alert"><ShieldAlert size={17} />正在操作当前登录令牌，可能退出此会话。</div>}
        {firstSuper && <div className="gov-alert"><ShieldAlert size={17} />启用超级管理员后，仅超级管理员可管理令牌。</div>}
        {action.error && <div className="error" role="alert">{action.error}</div>}
        <div className="modal-actions">
          <button disabled={action.busy} onClick={() => {
            if (revoke) close()
            else { action.reset(); setConfirm(false) }
          }}>{revoke ? '取消' : '返回修改'}</button>
          <button className={revoke ? 'danger' : 'primary'} disabled={action.busy} onClick={() => action.run(submit)}>
            {action.busy ? '提交中…' : '确认' + title}
          </button>
        </div>
      </> : <form className="stack" onSubmit={e => { e.preventDefault(); setConfirm(true) }}>
        {!token && <div className="form-grid">
          <label>持有人用户名<input required value={handle} maxLength={64} autoComplete="off" onChange={e => setHandle(e.target.value)} /></label>
          <label>有效期<select value={days} onChange={e => setDays(e.target.value)}>
            {['1', '7', '30', '90', '180', '365'].map(n => <option value={n} key={n}>{n} 天</option>)}
            <option value="">长期有效</option>
          </select></label>
          <label className="full">标签（可选）<input value={label} placeholder="用途或团队" onChange={e => setLabel(e.target.value)} /></label>
        </div>}
        <fieldset className="gov-choices">
          <legend>令牌权限</legend>
          {(Object.keys(scopeNames) as Scope[]).map(s => <label key={s}>
            <input type="checkbox" checked={scopes.includes(s)} disabled={implicit.includes(s)} onChange={e =>
              setSelected(e.target.checked ? [...selected, s] : selected.filter(v => v !== s))} />
            <span>{scopeNames[s]}<small className="mono">{s}</small></span>
          </label>)}
        </fieldset>
        {!!implicit.length && <div className="muted">系统自动包含的权限已勾选并锁定。</div>}
        {scopes.includes('admin') ? <div className="gov-alert"><ShieldAlert size={17} />平台管理员可审核路线、移动任务和管理研究桌。</div>
          : !scopes.includes('publish') && <div className="muted">当前所选权限无法登录控制台。数学组审核需勾选「研究发布与审核」。</div>}
        <div className="modal-actions">
          <button type="button" onClick={close}>取消</button>
          <button className="primary" type="submit" disabled={!handle.trim() || !scopes.length || !!unchanged}>核对权限</button>
        </div>
      </form>}
    </div>
  </Modal>
}

function IssuedDialog({ issued, finish }: { issued: Issued; finish: () => void }) {
  const [message, setMessage] = useState('')
  async function copy() {
    try {
      await navigator.clipboard.writeText(issued.token)
      setMessage('已复制到剪贴板，请妥善保存。')
    } catch {
      setMessage('浏览器未允许复制，请选中令牌后手动复制。')
    }
  }
  return <Modal title="已签发令牌" onClose={() => setMessage('请确认已保存令牌，再点击下方按钮关闭。')}>
    <div className="stack gov">
      <div className="gov-alert"><ShieldAlert size={17} />令牌仅在此处显示一次。关闭后无法再次查看。</div>
      <div><strong>{issued.handle}</strong> · {issued.expires_at ? '到期时间 ' + time(issued.expires_at) : '长期有效'}</div>
      <Scopes scopes={issued.scopes} />
      <textarea data-onetime-secret aria-label="新令牌" className="mono" rows={2} spellCheck={false} autoComplete="off" readOnly value={issued.token}
        onFocus={e => e.target.select()} />
      {message && <div role="status">{message}</div>}
      <div className="modal-actions">
        <button onClick={copy}><Copy size={15} />复制令牌</button>
        <button className="primary" onClick={finish}>我已保存，关闭</button>
      </div>
    </div>
  </Modal>
}
